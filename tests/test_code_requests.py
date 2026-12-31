import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from apple_accounts import account_for_cart_items, group_items_by_apple_account
from code_flow import normalize_verification_code, public_code_state
from config import Content, Settings
from db import Database
from handlers.admin import ReplyToCodeRequest, build_admin_router
from handlers.cart import build_cart_router
from webapp import create_app

ROOT = Path(__file__).resolve().parents[1]


def make_db(tmp_path):
    db = Database(tmp_path / "requests.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    db.import_catalog(payload)
    return db


def make_paid_order(db, product_ids, user_id=1):
    db.ensure_user(user_id, "buyer", "Покупатель")
    for product_id in product_ids:
        db.toggle_cart(user_id, int(product_id))
    db.toggle_offer(user_id)
    order_id = db.create_order_from_cart(user_id)
    db.mark_order_paid(order_id, 14)
    return order_id


def test_split_orders_by_apple_account(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "buyer", "Покупатель")
    products = db.list_products(active_only=True)
    sber = next(p for p in products if p["sku"] == "sber")
    other = next(p for p in products if p["sku"] != "sber")
    settings = Settings(
        apple_id_login="default@example.com",
        apple_id_password="default-pass",
        apple_id_accounts={"sber": ("sber@example.com", "sber-pass")},
    )
    db.toggle_cart(1, int(sber["id"]))
    db.toggle_cart(1, int(other["id"]))
    db.upsert_promo("SPLIT15", 15)
    db.set_user_promo(1, "SPLIT15")
    db.toggle_offer(1)
    totals = db.calc_cart(1)
    accounts = account_for_cart_items(totals.items, settings)

    order_ids = db.create_orders_by_apple_account(1, accounts)

    assert len(order_ids) == 2
    orders = [db.get_order(order_id) for order_id in order_ids]
    assert {order["apple_account"] for order in orders} == {
        "default@example.com",
        "sber@example.com",
    }
    assert sum(int(order["total"]) for order in orders) == totals.total
    for order_id in order_ids:
        items = db.get_order_items(order_id)
        groups = group_items_by_apple_account(items, settings)
        assert len(groups) == 1
        assert groups[0].login == db.get_order(order_id)["apple_account"]
    assert db.calc_cart(1).is_empty
    assert db.is_offer_accepted(1) is False
    db.close()


def test_code_request_lifecycle_and_ttl(tmp_path):
    db = make_db(tmp_path)
    product = db.list_products(active_only=True)[0]
    order_id = make_paid_order(db, [int(product["id"])])

    first = db.create_code_request(
        order_id, 1, apple_account="default@example.com", ttl_minutes=10
    )
    assert first is not None
    assert first["status"] == "pending"
    assert first["expires_at"]
    second = db.create_code_request(
        order_id, 1, apple_account="default@example.com", ttl_minutes=10
    )
    assert second is not None and int(second["id"]) > int(first["id"])
    assert db.get_code_request(int(first["id"]))["status"] == "replaced"

    status, row = db.fulfill_code_request(int(second["id"]), "123456", 999)
    assert status == "ok" and row is not None
    assert row["status"] == "fulfilled" and row["code_value"] == "123456"
    assert db.get_order(order_id)["code_value"] == "123456"

    status, row = db.fulfill_code_request(int(second["id"]), "654321", 999)
    assert status == "updated" and row is not None
    assert row["code_value"] == "654321"
    latest = db.get_latest_code_request(order_id, "default@example.com")
    assert public_code_state(latest)["code"] == "654321"

    # Новая заявка вытесняет старую, даже если код уже был выдан.
    third = db.create_code_request(
        order_id, 1, apple_account="default@example.com", ttl_minutes=10
    )
    assert third is not None
    assert db.get_code_request(int(second["id"]))["status"] == "replaced"
    assert db.get_latest_code_request(order_id, "default@example.com")["status"] == "pending"

    # Истёкшая заявка не выдаёт код и не даёт повторно сохранить код.
    expired_request = db.create_code_request(
        order_id, 1, apple_account="other@example.com", ttl_minutes=0
    )
    assert expired_request is not None
    expired = db.get_code_request(int(expired_request["id"]))
    assert expired["status"] == "expired"
    status, _ = db.fulfill_code_request(int(expired_request["id"]), "111111", 999)
    assert status == "expired"
    assert public_code_state(db.get_latest_code_request(order_id, "other@example.com"))["code"] == ""

    assert normalize_verification_code("123 456") == "123456"
    assert normalize_verification_code("12-34-56") == "123456"
    assert normalize_verification_code("12345") == ""
    assert normalize_verification_code("abcdef") == ""
    db.close()


class FakeSentMessage:
    def __init__(self, message_id: int, chat_id: int) -> None:
        self.message_id = message_id
        self.chat = SimpleNamespace(id=chat_id)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, dict]] = []
        self.edited: list[dict] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((int(chat_id), text, kwargs))
        return FakeSentMessage(message_id=500 + len(self.sent), chat_id=int(chat_id))

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, **kwargs):
        self.sent.append(
            (
                int(chat_id),
                caption or "",
                {"reply_markup": reply_markup, "photo": photo, **kwargs},
            )
        )
        return FakeSentMessage(message_id=500 + len(self.sent), chat_id=int(chat_id))

    async def edit_message_text(self, **kwargs):
        self.edited.append(kwargs)


def test_web_code_request_per_account_and_ttl(tmp_path):
    db = make_db(tmp_path)
    products = db.list_products(active_only=True)
    sber = next(p for p in products if p["sku"] == "sber")
    other = next(p for p in products if p["sku"] != "sber")
    order_id = make_paid_order(db, [int(sber["id"]), int(other["id"])])
    token = db.ensure_public_token(order_id)
    settings = Settings(
        admin_ids=(900,),
        public_base_url="https://example.test",
        apple_id_login="default@example.com",
        apple_id_password="default-pass",
        apple_id_accounts={"sber": ("sber@example.com", "sber-pass")},
        code_ttl_minutes=10,
    )
    bot = FakeBot()
    app = create_app(db, settings, Content(), bot=bot)

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.get(f"/payment/return?orderId={token}")
            assert r.status == 200
            page = await r.text()
            assert 'data-account-key="sber@example.com"' in page
            assert 'data-account-key="default@example.com"' in page
            assert "Apple ID: sber@example.com" in page
            assert "Apple ID: default@example.com" in page

            r = await client.post(
                f"/api/orders/{token}/request-code",
                json={"account_key": "sber@example.com"},
            )
            assert r.status == 200
            data = await r.json()
            assert data["ok"] is True
            request_id = int(data["request_id"])
            assert data["account_key"] == "sber@example.com"
            assert data["requested_at"]
            assert data["expires_at"]
            assert data["expires_at_text"]
            assert db.get_latest_code_request(order_id, "default@example.com") is None
            request = db.get_latest_code_request(order_id, "sber@example.com")
            assert int(request["id"]) == request_id and request["status"] == "pending"

            assert len(bot.sent) == 1
            admin_id, text, _ = bot.sent[0]
            assert admin_id == 900
            assert f"Заявка №{request_id}" in text
            assert "Apple ID: <code>sber@example.com</code>" in text
            assert "ответьте на это сообщение" in text
            assert f"/code {request_id} 123456" in text
            mapped = db.find_code_request_by_message(900, 501)
            assert mapped is not None and int(mapped["id"]) == request_id

            r = await client.get(f"/api/orders/{token}/status")
            status_data = await r.json()
            states = {item["account_key"]: item for item in status_data["accounts"]}
            assert states["sber@example.com"]["request_id"] == request_id
            assert states["sber@example.com"]["status"] == "pending"
            assert states["default@example.com"]["status"] == "none"

            result, row = db.fulfill_code_request(request_id, "654321", 900)
            assert result == "ok" and row["code_value"] == "654321"
            r = await client.get(f"/api/orders/{token}/status")
            status_data = await r.json()
            states = {item["account_key"]: item for item in status_data["accounts"]}
            assert states["sber@example.com"]["code"] == "654321"
            assert states["default@example.com"]["code"] == ""

            # Несколько Apple ID в одном старом заказе: без ключа не угадываем.
            r = await client.post(f"/api/orders/{token}/request-code", json={})
            assert r.status == 400
            r = await client.post(
                f"/api/orders/{token}/request-code",
                json={"account_key": "unknown@example.com"},
            )
            assert r.status == 400

            # TTL: с нулевым сроком заявка сразу считается истёкшей.
            settings.code_ttl_minutes = 0
            r = await client.post(
                f"/api/orders/{token}/request-code",
                json={"account_key": "default@example.com"},
            )
            assert r.status == 200
            short_id = int((await r.json())["request_id"])
            assert db.get_code_request(short_id)["status"] == "expired"
            r = await client.get(f"/api/orders/{token}/status")
            states = {item["account_key"]: item for item in (await r.json())["accounts"]}
            assert states["default@example.com"]["status"] == "expired"
            assert states["default@example.com"]["code"] == ""

    asyncio.run(scenario())
    db.close()


def test_admin_reply_and_code_command(tmp_path):
    db = make_db(tmp_path)
    product = db.list_products(active_only=True)[0]
    order_id = make_paid_order(db, [int(product["id"])])
    request = db.create_code_request(
        order_id, 1, apple_account="default@example.com", ttl_minutes=10
    )
    assert request is not None
    request_id = int(request["id"])
    db.add_code_request_message(request_id, 999, 999, 555)

    reply_filter = ReplyToCodeRequest(db)
    matched = asyncio.run(
        reply_filter(
            SimpleNamespace(
                chat=SimpleNamespace(id=999),
                reply_to_message=SimpleNamespace(message_id=555),
            )
        )
    )
    assert isinstance(matched, dict)
    assert int(matched["code_request"]["id"]) == request_id
    not_matched = asyncio.run(
        reply_filter(
            SimpleNamespace(
                chat=SimpleNamespace(id=999),
                reply_to_message=SimpleNamespace(message_id=556),
            )
        )
    )
    assert not not_matched

    settings = Settings(admin_ids=(999,), public_base_url="https://example.test")
    router = build_admin_router(db, settings, Content(), ROOT / "data" / "catalog.json")
    handlers = {
        getattr(handler.callback, "__name__", ""): handler.callback
        for handler in router.message.handlers
    }

    class FakeState:
        async def clear(self) -> None:
            pass

    class FakeMessage:
        def __init__(self, text: str) -> None:
            self.text = text
            self.from_user = SimpleNamespace(id=999)
            self.bot = FakeBot()
            self.answers: list[str] = []

        async def answer(self, text, **kwargs):
            self.answers.append(text)

    reply_message = FakeMessage("123 456")
    # aiogram передаёт в handler значения из dict-результата фильтра как kwargs.
    asyncio.run(handlers["msg_reply_code"](reply_message, FakeState(), matched["code_request"]))
    updated = db.get_code_request(request_id)
    assert updated["status"] == "fulfilled" and updated["code_value"] == "123456"
    assert any("Код сохранён" in answer for answer in reply_message.answers)
    assert reply_message.bot.edited
    assert "Код уже передан" in reply_message.bot.edited[0]["text"]

    second = db.create_code_request(
        order_id, 1, apple_account="default@example.com", ttl_minutes=10
    )
    assert second is not None
    command_message = FakeMessage(f"/code {int(second['id'])} 654321")
    asyncio.run(handlers["cmd_code"](command_message, FakeState()))
    assert db.get_code_request(int(second["id"]))["code_value"] == "654321"
    assert any("Код сохранён" in answer for answer in command_message.answers)

    invalid_message = FakeMessage("/code not-a-number 654321")
    asyncio.run(handlers["cmd_code"](invalid_message, FakeState()))
    assert any("Использование" in answer for answer in invalid_message.answers)
    db.close()


def test_checkout_splits_demo_orders_by_apple_account(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "buyer", "Покупатель")
    products = db.list_products(active_only=True)
    sber = next(p for p in products if p["sku"] == "sber")
    other = next(p for p in products if p["sku"] != "sber")
    db.toggle_cart(1, int(sber["id"]))
    db.toggle_cart(1, int(other["id"]))
    db.toggle_offer(1)
    settings = Settings(
        payment_mode="demo",
        public_base_url="https://example.test",
        apple_id_login="default@example.com",
        apple_id_password="default-pass",
        apple_id_accounts={"sber": ("sber@example.com", "sber-pass")},
    )

    class FakeUser:
        id = 1

    class FakeMessage:
        def __init__(self) -> None:
            self.edits = []

        async def edit_text(self, text, reply_markup=None):
            self.edits.append((text, reply_markup))

    class FakeCallback:
        def __init__(self) -> None:
            self.data = "cart:pay:platega_card"
            self.from_user = FakeUser()
            self.bot = FakeBot()
            self.message = FakeMessage()
            self.answers = []

        async def answer(self, text="", **kwargs):
            self.answers.append(text)

    class FakeState:
        async def clear(self) -> None:
            pass

    router = build_cart_router(db, settings, Content(), None)
    handler = next(
        h.callback
        for h in router.callback_query.handlers
        if getattr(h.callback, "__name__", "") == "cb_cart_pay"
    )
    callback = FakeCallback()
    asyncio.run(handler(callback, FakeState()))

    orders = db.get_user_orders(1)
    assert len(orders) == 2
    assert all(order["status"] == "paid" for order in orders)
    assert {order["apple_account"] for order in orders} == {
        "default@example.com",
        "sber@example.com",
    }
    assert "разделены по Apple ID" in callback.message.edits[0][0]
    assert len(callback.bot.sent) == 2
    assert db.calc_cart(1).is_empty
    db.close()


def test_migration_from_old_code_requests_schema(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            subtotal INTEGER NOT NULL,
            discount INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL,
            promo_code TEXT,
            payment_id TEXT,
            payment_url TEXT,
            created_at TEXT NOT NULL,
            paid_at TEXT,
            support_until TEXT,
            payment_provider TEXT NOT NULL DEFAULT '',
            platform TEXT NOT NULL DEFAULT 'telegram',
            public_token TEXT,
            code_value TEXT,
            code_requested_at TEXT,
            code_sent_at TEXT
        );
        CREATE TABLE code_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        INSERT INTO code_requests(order_id, user_id, created_at)
        VALUES(1, 2, '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    db = Database(path)
    request_columns = {
        row["name"] for row in db._conn.execute("PRAGMA table_info(code_requests)").fetchall()
    }
    assert {
        "apple_account",
        "status",
        "code_value",
        "expires_at",
        "sent_at",
        "answered_by",
    } <= request_columns
    old_request = db._conn.execute("SELECT * FROM code_requests WHERE id = 1").fetchone()
    assert old_request["status"] == "expired"
    order_columns = {
        row["name"] for row in db._conn.execute("PRAGMA table_info(orders)").fetchall()
    }
    assert "apple_account" in order_columns
    db.close()
