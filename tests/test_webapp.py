import asyncio
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from config import Content, Settings
from db import Database
from services import activate_order
from webapp import create_app

ROOT = Path(__file__).resolve().parents[1]


def make_db(tmp_path):
    db = Database(tmp_path / "web.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    db.import_catalog(payload)
    return db


def make_paid_order(db):
    db.ensure_user(1, "buyer", "Покупатель")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    order_id = db.create_order_from_cart(1)
    db.mark_order_paid(order_id, 14)
    token = db.ensure_public_token(order_id)
    return order_id, token, product


def test_public_token_and_code_api(tmp_path):
    db = make_db(tmp_path)
    order_id, token, product = make_paid_order(db)
    assert token.startswith("ord_")
    assert db.get_order_by_public_token(token)["id"] == order_id
    assert db.ensure_public_token(order_id) == token
    assert db.set_order_code(order_id, "123456") is True
    assert db.get_order(order_id)["code_value"] == "123456"
    db.mark_code_requested(order_id)
    assert db.get_order(order_id)["code_value"] is None
    db.close()


def test_order_install_manifest_and_code_flow(tmp_path):
    db = make_db(tmp_path)
    order_id, token, product = make_paid_order(db)
    settings = Settings(
        public_base_url="https://takt-planer.ru",
        apple_id_login="test@example.com",
        apple_id_password="secret-pass",
        yandex_disk_public_url="https://disk.yandex.ru/d/test",
        link_ttl_hours=24,
    )
    content = Content()
    app = create_app(db, settings, content)

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.get(f"/payment/return?orderId={token}")
            assert r.status == 200
            text = await r.text()
            assert "Готово к установке" in text
            assert product["name"] in text
            assert "test@example.com" in text
            assert "secret-pass" in text
            assert f"/download/{token}/{product['id']}" in text
            assert "Отключите VPN" in text

            r = await client.get(f"/download/{token}/{product['id']}")
            assert r.status == 200
            text = await r.text()
            assert "itms-services://" in text
            assert "manifest.plist" in text
            assert "Установка ещё не завершена" in text

            r = await client.get(f"/download/{token}/{product['id']}/manifest.plist")
            assert r.status == 200
            manifest = await r.text()
            assert "software-package" in manifest
            assert f"https://takt-planer.ru/download/{token}/{product['id']}/app.ipa" in manifest
            assert product["name"] in manifest

            r = await client.post(f"/api/orders/{token}/request-code")
            assert r.status == 200
            data = await r.json()
            assert data["ok"] is True
            assert db.get_order(order_id)["code_requested_at"]

            r = await client.get(f"/api/orders/{token}/status")
            data = await r.json()
            assert data["ok"] is True and data["code"] == ""

            db.set_order_code(order_id, "654321")
            r = await client.get(f"/api/orders/{token}/status")
            data = await r.json()
            assert data["code"] == "654321"

            r = await client.get("/payment/return?orderId=ord_missing")
            assert r.status == 404

    asyncio.run(scenario())
    db.close()


def test_delivery_uses_public_order_page_when_configured(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "buyer", "Покупатель")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    order_id = db.create_order_from_cart(1)
    settings = Settings(public_base_url="https://takt-planer.ru")
    content = Content()

    class FakeBot:
        def __init__(self):
            self.sent = []
            self.photos = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text, kwargs))

        async def send_photo(self, chat_id, photo, caption=None, reply_markup=None, **kwargs):
            self.photos.append((chat_id, photo, caption, reply_markup))

    bot = FakeBot()
    asyncio.run(
        activate_order(bot, db, settings, content, order_id, payment_id="demo")
    )
    assert not bot.sent
    assert len(bot.photos) == 1
    chat_id, photo, caption, reply_markup = bot.photos[0]
    assert chat_id == 1
    assert "Оплата получена" in caption
    assert Path(getattr(photo, "path", str(photo))) == ROOT / "assets" / "warning.jpg"
    token = db.get_order(order_id)["public_token"]
    assert token
    button = reply_markup.inline_keyboard[0][0]
    assert button.text == "📲 Открыть заказ и установить"
    assert button.url == f"https://takt-planer.ru/payment/return?orderId={token}"
    db.close()


def test_order_uses_sku_specific_apple_account(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "buyer", "Покупатель")
    products = db.list_products(active_only=True)
    sber = next(p for p in products if p["sku"] == "sber")
    other = next(p for p in products if p["sku"] != "sber")
    settings = Settings(
        public_base_url="https://example.test",
        apple_id_login="default@example.com",
        apple_id_password="default-pass",
        apple_id_accounts={"sber": ("account2@example.com", "account2-pass")},
    )
    app = create_app(db, settings, Content())

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            db.toggle_cart(1, int(sber["id"]))
            db.toggle_offer(1)
            sber_order = db.create_order_from_cart(1)
            db.mark_order_paid(sber_order, 14)
            sber_token = db.ensure_public_token(sber_order)
            r = await client.get(f"/payment/return?orderId={sber_token}")
            assert r.status == 200
            text = await r.text()
            assert "account2@example.com" in text
            assert "account2-pass" in text
            assert "default@example.com" not in text
            assert "Вслед" in text

            db.toggle_cart(1, int(other["id"]))
            db.toggle_offer(1)
            other_order = db.create_order_from_cart(1)
            db.mark_order_paid(other_order, 14)
            other_token = db.ensure_public_token(other_order)
            r = await client.get(f"/payment/return?orderId={other_token}")
            assert r.status == 200
            text = await r.text()
            assert "default@example.com" in text
            assert "default-pass" in text
            assert "account2@example.com" not in text

    asyncio.run(scenario())
    db.close()


def test_platega_callback_activates_order_and_checks_auth(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "buyer", "Покупатель")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    order_id = db.create_order_from_cart(1)
    db.set_order_payment(order_id, "tx-1", "https://pay.example/1", provider="platega_qr")
    order = db.get_order(order_id)
    settings = Settings(
        payment_mode="live",
        platega_merchant_id="merchant-1",
        platega_secret="secret-1",
        stars_per_rub=0,
    )
    app = create_app(db, settings, Content())
    headers = {"X-MerchantId": "merchant-1", "X-Secret": "secret-1"}
    payload = {
        "id": "tx-1",
        "amount": float(order["total"]),
        "currency": "RUB",
        "status": "CONFIRMED",
        "paymentMethod": 2,
        "payload": f"order:{order_id}",
    }

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.post(
                "/api/payments/platega/callback",
                json=payload,
                headers={"X-MerchantId": "merchant-1", "X-Secret": "wrong"},
            )
            assert r.status == 401
            assert db.get_order(order_id)["status"] == "pending"

            r = await client.post(
                "/api/payments/platega/callback",
                json={**payload, "amount": 1},
                headers=headers,
            )
            assert r.status == 400
            assert db.get_order(order_id)["status"] == "pending"

            r = await client.post(
                "/api/payments/platega/callback", json=payload, headers=headers
            )
            assert r.status == 200
            assert db.get_order(order_id)["status"] == "paid"
            assert db.get_order_by_payment_id("tx-1")["id"] == order_id

            # Повторный колбэк идемпотентен.
            r = await client.post(
                "/api/payments/platega/callback", json=payload, headers=headers
            )
            assert r.status == 200

            # CANCELED отменяет ожидающий заказ, поздний CONFIRMED возвращает оплату.
            db.toggle_cart(1, int(product["id"]))
            db.toggle_offer(1)
            second_id = db.create_order_from_cart(1)
            db.set_order_payment(second_id, "tx-2", "https://pay.example/2", provider="platega_card")
            second = db.get_order(second_id)
            second_payload = {
                "id": "tx-2",
                "amount": float(second["total"]),
                "currency": "RUB",
                "status": "CANCELED",
                "paymentMethod": 11,
            }
            r = await client.post(
                "/api/payments/platega/callback", json=second_payload, headers=headers
            )
            assert r.status == 200
            assert db.get_order(second_id)["status"] == "canceled"
            r = await client.post(
                "/api/payments/platega/callback",
                json={**second_payload, "status": "CONFIRMED"},
                headers=headers,
            )
            assert r.status == 200
            assert db.get_order(second_id)["status"] == "paid"

    asyncio.run(scenario())
    db.close()


def test_settings_parse_sku_specific_apple_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("APPLE_ID_LOGIN", "default@example.com")
    monkeypatch.setenv("APPLE_ID_PASSWORD", "default-pass")
    monkeypatch.setenv("APPLE_ID_SBER_LOGIN", "account2@example.com")
    monkeypatch.setenv("APPLE_ID_SBER_PASSWORD", "account2-pass")
    settings = Settings.from_env(tmp_path / "missing.env")
    assert settings.apple_id_login == "default@example.com"
    assert settings.apple_id_password == "default-pass"
    assert settings.apple_id_accounts["sber"] == ("account2@example.com", "account2-pass")
