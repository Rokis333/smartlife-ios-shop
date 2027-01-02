import asyncio
import json
from pathlib import Path

from config import Content, Settings
from db import Database
from payment_manager import PaymentManager
from payments import (
    CryptoBotClient,
    PlategaClient,
    method_label,
    stars_for_rub,
)
from platforms import internal_user_id, platform_from_internal_id
from screens import cart_screen, order_detail_screen
from services import send_stars_invoice

ROOT = Path(__file__).resolve().parents[1]


def make_db(tmp_path):
    db = Database(tmp_path / "payments.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    db.import_catalog(payload)
    return db


def test_platform_ids_do_not_collide():
    tg = internal_user_id("telegram", 123)
    vk = internal_user_id("vk", 123)
    mx = internal_user_id("max", 123)
    assert len({tg, vk, mx}) == 3
    assert platform_from_internal_id(tg) == "telegram"
    assert platform_from_internal_id(vk) == "vk"
    assert platform_from_internal_id(mx) == "max"


def test_stars_for_rub_and_labels():
    assert stars_for_rub(0.5, 249) == 125
    assert stars_for_rub(1, 1) == 1
    assert method_label("platega_qr") == "QR / СБП (Platega)"


def test_payment_manager_methods_per_platform():
    demo = PaymentManager(Settings())
    assert demo.available_methods("telegram") == [
        "platega_card", "platega_qr", "telegram_stars", "cryptobot"
    ]
    assert demo.available_methods("vk") == ["platega_card", "platega_qr"]
    assert demo.available_methods("max") == ["platega_card", "platega_qr"]
    labels = dict(demo.labels("telegram", 249))
    assert "125 ⭐" in labels["telegram_stars"]
    assert "Platega" in labels["platega_card"]
    assert "CryptoBot" in labels["cryptobot"]
    asyncio.run(demo.close())

    live_stars_only = PaymentManager(
        Settings(payment_mode="live", stars_per_rub=0.5)
    )
    assert live_stars_only.available_methods("telegram") == ["telegram_stars"]
    assert live_stars_only.available_methods("vk") == []
    asyncio.run(live_stars_only.close())

    live_all = PaymentManager(
        Settings(
            payment_mode="live",
            platega_merchant_id="merchant",
            platega_secret="secret",
            cryptobot_token="token",
            stars_per_rub=0,
        )
    )
    assert live_all.available_methods("telegram") == [
        "platega_card", "platega_qr", "cryptobot"
    ]
    assert live_all.available_methods("vk") == ["platega_card", "platega_qr"]
    assert live_all.available_methods("max") == ["platega_card", "platega_qr"]
    asyncio.run(live_all.close())


def test_platform_native_payment_hooks():
    manager = PaymentManager(Settings(payment_mode="live", stars_per_rub=0, vk_payment_methods="platega_card,platega_qr,vk_pay"))
    assert "vk_pay" not in manager.available_methods("vk")

    async def create_vk(order, return_url):
        return "vk-1", "https://vk.example/pay"

    async def check_vk(order):
        return "paid"

    manager.register_native("vk_pay", create_vk, check_vk)
    assert "vk_pay" in manager.available_methods("vk")
    assert "vk_pay" not in manager.available_methods("max")
    order = {"id": 1, "total": 249, "user_id": 10, "payment_provider": "vk_pay"}
    assert asyncio.run(manager.create_payment("vk_pay", order, "https://vk.ru")) == ("vk-1", "https://vk.example/pay")
    assert asyncio.run(manager.check_order(order)) == "paid"
    asyncio.run(manager.close())


def test_platega_card_and_sbp_payloads():
    client = PlategaClient("merchant", "secret")
    calls = []

    async def fake_request(method, path, payload=None):
        calls.append({"method": method, "path": path, "payload": payload})
        if path == "/transaction/process":
            return {
                "transactionId": "tx-1",
                "redirect": "https://pay.example/1",
                "status": "PENDING",
            }
        return {"id": "tx-1", "status": "CONFIRMED"}

    client._request = fake_request
    result = asyncio.run(
        client.create_payment(
            amount_rub=249,
            description="Заказ #1",
            return_url="https://t.me/bot?start=order_1",
            payment_method=2,
            order_id=1,
            user_id=10,
            buyer_email="10@telegram.org",
        )
    )
    assert result["transactionId"] == "tx-1"
    assert calls[0]["method"] == "POST"
    assert calls[0]["path"] == "/transaction/process"
    payload = calls[0]["payload"]
    assert payload["paymentMethod"] == 2
    assert payload["paymentDetails"] == {"amount": 249, "currency": "RUB"}
    assert payload["return"] == "https://t.me/bot?start=order_1"
    assert payload["failedUrl"] == "https://t.me/bot?start=order_1"
    assert payload["payload"] == "order:1"
    assert payload["orderId"] == "1"
    assert payload["metadata"] == {"user_email": "10@telegram.org", "userId": "10"}

    asyncio.run(
        client.create_payment(
            amount_rub=100,
            description="Заказ #2",
            return_url="https://t.me/bot?start=order_2",
            payment_method=11,
            order_id=2,
            user_id=11,
            buyer_email="11@telegram.org",
        )
    )
    assert calls[1]["payload"]["paymentMethod"] == 11

    transaction = asyncio.run(client.get_transaction("tx-1"))
    assert transaction["status"] == "CONFIRMED"
    assert calls[2]["method"] == "GET" and calls[2]["path"] == "/transaction/tx-1"
    asyncio.run(client.close())


def test_payment_manager_platega_create_and_status():
    manager = PaymentManager(
        Settings(
            payment_mode="live",
            platega_merchant_id="merchant",
            platega_secret="secret",
            stars_per_rub=0,
            telegram_payment_methods="platega_card,platega_qr",
        )
    )
    calls = []

    async def fake_request(method, path, payload=None):
        calls.append((method, path, payload))
        if path == "/transaction/process":
            return {"transactionId": "tx-9", "redirect": "https://pay.example/9"}
        return {"id": "tx-9", "status": "CONFIRMED"}

    manager.platega._request = fake_request
    order = {
        "id": 9,
        "total": 500,
        "user_id": 42,
        "platform": "telegram",
        "payment_provider": "platega_qr",
        "payment_id": "tx-9",
    }
    assert asyncio.run(manager.create_payment("platega_qr", order, "https://t.me/bot")) == (
        "tx-9",
        "https://pay.example/9",
    )
    assert calls[0][2]["paymentMethod"] == 2
    assert calls[0][2]["metadata"]["user_email"] == "42@telegram.org"
    assert asyncio.run(manager.check_order(order)) == "paid"
    async def canceled(method, path, payload=None):
        return {"status": "CANCELED"}

    manager.platega._request = canceled
    assert asyncio.run(manager.check_order(order)) == "canceled"
    asyncio.run(manager.close())


def test_platega_buyer_identifier_is_stable_for_other_platforms():
    manager = PaymentManager(
        Settings(
            payment_mode="live",
            platega_merchant_id="merchant",
            platega_secret="secret",
            stars_per_rub=0,
            vk_payment_methods="platega_qr",
        )
    )
    calls = []

    async def fake_request(method, path, payload=None):
        calls.append(payload)
        return {"transactionId": f"tx-{len(calls)}", "redirect": "https://pay.example/1"}

    manager.platega._request = fake_request
    first = {"id": 1, "total": 100, "user_id": 77, "platform": "vk"}
    second = {"id": 2, "total": 200, "user_id": 77, "platform": "vk"}
    asyncio.run(manager.create_payment("platega_qr", first, "https://vk.com"))
    asyncio.run(manager.create_payment("platega_qr", second, "https://vk.com"))
    assert calls[0]["metadata"]["user_email"] == "77@mail.ru"
    assert calls[1]["metadata"]["user_email"] == "77@mail.ru"
    asyncio.run(manager.close())


def test_cryptobot_create_invoice_payload():
    client = CryptoBotClient("token")
    calls = []

    async def fake_request(method, path, *, params=None, payload=None):
        calls.append({"method": method, "path": path, "params": params, "payload": payload})
        if path == "/createInvoice":
            return {"invoice_id": 555, "bot_invoice_url": "https://t.me/CryptoBot?start=555", "status": "active"}
        return {"items": [{"invoice_id": 555, "status": "paid"}]}

    client._request = fake_request
    invoice = asyncio.run(
        client.create_invoice(amount_rub=249, description="Заказ #1", payload="order:1")
    )
    assert invoice["invoice_id"] == 555
    assert calls[0]["method"] == "POST" and calls[0]["path"] == "/createInvoice"
    body = calls[0]["payload"]
    assert body["currency_type"] == "fiat" and body["fiat"] == "RUB"
    assert body["amount"] == "249" and body["payload"] == "order:1"
    asyncio.run(client.close())


def test_cart_screen_renders_method_buttons(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "u", "User")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    text, kb = cart_screen(
        db,
        Content(),
        Settings(),
        1,
        payment_methods=[("platega_card", "Карта"), ("telegram_stars", "Звёзды")],
    )
    buttons = [b for row in kb.inline_keyboard for b in row]
    cbs = [b.callback_data for b in buttons if b.callback_data]
    assert "cart:pay:platega_card" in cbs
    assert "cart:pay:telegram_stars" in cbs
    db.close()


def test_stars_order_screen_and_invoice(tmp_path):
    db = make_db(tmp_path)
    db.ensure_user(1, "u", "User")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    order_id = db.create_order_from_cart(1, platform="telegram")
    db.set_order_payment(order_id, None, None, provider="telegram_stars")
    order = db.get_order(order_id)
    assert order["payment_provider"] == "telegram_stars"
    assert order["platform"] == "telegram"
    screen = order_detail_screen(db, Content(), Settings(), 1, order_id)
    assert screen is not None
    buttons = [b for row in screen[1].inline_keyboard for b in row]
    cbs = [b.callback_data for b in buttons if b.callback_data]
    assert f"order:stars:{order_id}" in cbs
    assert f"order:check:{order_id}" not in cbs

    class FakeBot:
        def __init__(self):
            self.calls = []

        async def send_invoice(self, **kwargs):
            self.calls.append(kwargs)

    bot = FakeBot()
    settings = Settings(stars_per_rub=0.5)
    asyncio.run(send_stars_invoice(bot, db, settings, Content(), order))
    call = bot.calls[0]
    assert call["currency"] == "XTR" and call["provider_token"] == ""
    assert call["payload"] == f"stars:{order_id}"
    assert call["prices"][0].amount == stars_for_rub(0.5, int(order["total"]))
    db.close()
