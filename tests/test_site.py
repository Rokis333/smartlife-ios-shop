import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from config import Content, Settings
from db import Database
from utils import money
from webapp import create_app

ROOT = Path(__file__).resolve().parents[1]


def make_db(tmp_path):
    db = Database(tmp_path / "site.db")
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


class FakeBot:
    def __init__(self, username: str = "smartLife_AppsBot") -> None:
        self.me = SimpleNamespace(username=username)


def test_catalog_cards_clickable_with_icons_and_product_page(tmp_path):
    db = make_db(tmp_path)
    products = db.list_products(active_only=True)
    app = create_app(
        db,
        Settings(
            public_base_url="https://example.test",
            support_url="https://t.me/smartLife_AppsBot",
        ),
        Content(),
    )

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.get("/catalog")
            assert r.status == 200
            page = await r.text()
            assert '<div class="browser-top-cover" aria-hidden="true"></div>' in page
            assert 'class="help-fab"' not in page
            for product in products:
                sku = str(product["sku"])
                assert f'href="/catalog/{sku}"' in page
                assert f'src="/static/app_icons/{sku}.png"' in page
                assert 'class="app-row app-link"' in page

            r = await client.get("/static/app_icons/sber.png")
            assert r.status == 200
            assert r.content_type == "image/png"
            assert len(await r.read()) > 100

            r = await client.get("/catalog/sber")
            assert r.status == 200
            product_page = await r.text()
            assert "Сбербанк Онлайн" in product_page
            assert "Банковские приложения" in product_page
            assert 'src="/static/app_icons/sber.png"' in product_page
            assert "https://t.me/smartLife_AppsBot" in product_page
            assert "Открыть Telegram-бота" in product_page
            assert 'href="/catalog"' in product_page

            r = await client.get("/catalog/no-such-app")
            assert r.status == 404
            assert "Приложение не найдено" in await r.text()

            hidden = products[0]
            db.update_product(int(hidden["id"]), is_active=False)
            r = await client.get(f"/catalog/{hidden['sku']}")
            assert r.status == 404

    asyncio.run(scenario())
    db.close()


def test_order_page_qr_link_and_support_button_with_bot_fallback(tmp_path):
    db = make_db(tmp_path)
    order_id, token, product = make_paid_order(db)
    settings = Settings(
        public_base_url="https://example.test",
        apple_id_login="test@example.com",
        apple_id_password="secret-pass",
    )
    app = create_app(db, settings, Content(), bot=FakeBot())

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.get(f"/payment/return?orderId={token}")
            assert r.status == 200
            page = await r.text()
            assert 'id="other-device-btn"' in page
            assert 'id="link-box" class="link-box"' in page
            assert 'class="qr-image"' in page
            assert f'src="https://example.test/api/orders/{token}/qr.svg"' in page
            assert (
                f'href="https://example.test/payment/return?orderId={token}"'
                in page
            )
            assert "Написать в поддержку" in page
            assert 'href="https://t.me/smartLife_AppsBot"' in page
            assert "function toggleLinkBox()" in page

            # Пошаговый мастер инструкции и состояние ожидания кода.
            assert 'id="wizard-card"' in page
            assert page.count('class="step-block wizard-step"') == 8
            assert 'data-step="1"' in page and 'data-step="8"' in page
            assert 'id="wizard-home"' in page
            assert 'id="wizard-back"' in page
            assert 'id="wizard-next"' in page
            assert "Шаг 1 из 8" in page
            assert "Ожидаем код…" in page
            assert 'class="code-spinner"' in page
            assert 'class="code-timer"' in page
            assert "function wizardNext()" in page
            assert "function startCodeWaiting" in page
            assert "function updateCodeTimer" in page

            r = await client.get(f"/api/orders/{token}/qr.svg")
            assert r.status == 200
            assert r.content_type == "image/svg+xml"
            svg = await r.text()
            assert svg.startswith("<svg")
            assert "<path d=" in svg
            assert 'fill="#ffffff"' in svg

            r = await client.get("/api/orders/ord_missing/qr.svg")
            assert r.status == 404

    asyncio.run(scenario())
    db.close()


def test_prices_page_and_support_contact_are_public(tmp_path):
    db = make_db(tmp_path)
    products = db.list_products(active_only=True)
    content = Content(
        brand_name="SmartlifeApp",
        support_url="https://t.me/smartLife_AppsBot",
    )
    app = create_app(
        db,
        Settings(public_base_url="https://example.test"),
        content,
        bot=FakeBot(),
    )

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.get("/")
            assert r.status == 200
            home = await r.text()
            assert "SmartlifeApp" in home
            assert 'id="support-contact"' in home
            assert "тикет-систему в Telegram-боте" in home
            assert "https://t.me/smartLife_AppsBot" in home
            assert 'href="/prices"' in home

            r = await client.get("/prices")
            assert r.status == 200
            page = await r.text()
            assert "Цены и тарифы" in page
            assert "тикет-систему в Telegram-боте" in page
            assert "https://t.me/smartLife_AppsBot" in page
            for product in products:
                assert str(product["name"]) in page
                assert money(product["price_rub"]) in page
            assert 'href="/catalog"' in page

    asyncio.run(scenario())
    db.close()


def test_legal_pages_and_footer_links(tmp_path):
    db = make_db(tmp_path)
    content = Content(
        brand_name="SmartlifeApp",
        support_url="https://t.me/smartLife_AppsBot",
        privacy_url="https://smartappp.ru/privacy",
        terms_url="https://smartappp.ru/terms",
    )
    app = create_app(
        db,
        Settings(public_base_url="https://smartappp.ru"),
        content,
        bot=FakeBot(),
    )

    async def scenario():
        async with TestClient(TestServer(app)) as client:
            r = await client.get("/")
            assert r.status == 200
            home = await r.text()
            assert 'href="/privacy"' in home
            assert 'href="/terms"' in home
            assert "Политика конфиденциальности" in home
            assert "Пользовательское соглашение" in home

            r = await client.get("/privacy")
            assert r.status == 200
            privacy = await r.text()
            assert "Политика конфиденциальности" in privacy
            assert "2 января 2027" in privacy
            assert "SmartlifeApp" in privacy
            assert "https://smartappp.ru" in privacy
            assert "https://t.me/smartLife_AppsBot" in privacy
            assert "1. Общие положения" in privacy
            assert "7. Изменения в Политике" in privacy
            assert 'href="/terms"' in privacy

            r = await client.get("/terms")
            assert r.status == 200
            terms = await r.text()
            assert "Пользовательское соглашение" in terms
            assert "2 января 2027" in terms
            assert "SmartlifeApp" in terms
            assert "https://smartappp.ru" in terms
            assert "https://t.me/smartLife_AppsBot" in terms
            assert "персональную страницу заказа" in terms
            assert "10. Контактная информация" in terms
            assert 'href="/privacy"' in terms

    asyncio.run(scenario())
    db.close()
