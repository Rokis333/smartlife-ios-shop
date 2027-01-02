import json
from pathlib import Path

import pytest

from config import Content, Settings
from db import Database
from screens import (
    btn,
    cart_screen,
    catalog_screen,
    category_screen,
    main_inline_kb,
    order_detail_screen,
    orders_screen,
    payment_pending_screen,
    profile_screen,
)
from services import build_item_messages, summary_kb, summary_text

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    database.import_catalog(payload)
    yield database
    database.close()


@pytest.fixture
def content():
    return Content()


@pytest.fixture
def settings():
    return Settings(link_ttl_hours=24, support_days=14)


def all_buttons(kb):
    if kb is None:
        return []
    return [button for row in kb.inline_keyboard for button in row]


def test_main_menu_buttons(content):
    kb = main_inline_kb(content)
    buttons = all_buttons(kb)
    labels = [b.text for b in buttons]
    assert any("Каталог" in label for label in labels)
    assert any("Корзина" in label for label in labels)
    assert all(b.style == "primary" for b in buttons)
    assert len(kb.inline_keyboard[0]) == 1
    assert kb.inline_keyboard[0][0].text == "🛍 Каталог"
    assert all(len(row) > 1 for row in kb.inline_keyboard[1:])
    assert all(len(b.callback_data.encode("utf-8")) <= 64 for b in buttons if b.callback_data)


def test_inline_button_colors(db, content, settings):
    assert btn("🛍 Каталог", "catalog").style == "primary"
    assert btn("📱 Открыть QR / СБП", "pay").style == "success"
    assert btn("✖️ Отмена", "cancel").style == "danger"
    assert btn("1 / 3", "noop").style is None
    assert all(button.style == "primary" for button in all_buttons(summary_kb()))

    db.ensure_user(1, "tester", "Тест")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    db.toggle_offer(1)
    _, kb = cart_screen(
        db,
        content,
        settings,
        1,
        payment_methods=[("telegram_stars", "⭐ Оплатить звёздами")],
    )
    buttons = all_buttons(kb)
    assert any(b.style == "danger" and b.text.startswith("❌ Убрать") for b in buttons)
    assert any(b.style == "success" and "Оплатить" in b.text for b in buttons)
    assert any(b.style == "primary" and "Главное меню" in b.text for b in buttons)


def test_catalog_and_category_screens(db, content, settings):
    db.ensure_user(1, "tester", "Тест")
    text, kb = catalog_screen(db, content, settings, 1)
    assert "Каталог приложений" in text
    buttons = all_buttons(kb)
    assert any("Банковские приложения" in b.text for b in buttons)
    assert any(b.callback_data and b.callback_data.startswith("toggle:") for b in buttons)

    category = db.get_categories_with_counts()[0]
    screen = category_screen(db, content, settings, 1, int(category["id"]), 1)
    assert screen is not None
    text, kb = screen
    assert category["title"] in text
    assert any(b.callback_data and b.callback_data.startswith("toggle:") for b in all_buttons(kb))

    assert category_screen(db, content, settings, 1, 99999, 1) is None


def test_cart_screen_states(db, content, settings):
    db.ensure_user(1, "tester", "Тест")
    text, kb = cart_screen(db, content, settings, 1)
    assert "Корзина пуста" in text

    product = db.list_products(category_id=None, active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    text, kb = cart_screen(db, content, settings, 1)
    assert product["name"] in text
    assert "К оплате" in text
    assert any("Принимаю условия оферты" in b.text for b in all_buttons(kb))

    db.toggle_offer(1)
    text, kb = cart_screen(db, content, settings, 1)
    assert "Условия Публичной оферты приняты" in text
    assert any("Оплатить" in b.text for b in all_buttons(kb))

    db.upsert_promo("TEST15", 15, max_uses=10)
    db.set_user_promo(1, "TEST15")
    text, kb = cart_screen(db, content, settings, 1)
    assert "TEST15" in text
    assert "−15%" in text


def test_profile_orders_and_order_detail(db, content, settings):
    db.ensure_user(7, "buyer", "Покупатель")
    text, kb = profile_screen(db, content, settings, 7, "Покупатель")
    assert "ID: <code>7</code>" in text
    assert "Оплаченных заказов: 0" in text

    text, kb = orders_screen(db, content, settings, 7)
    assert "Заказов пока нет" in text

    product = db.list_products(active_only=True)[0]
    db.toggle_cart(7, int(product["id"]))
    db.toggle_offer(7)
    order_id = db.create_order_from_cart(7)
    db.mark_order_paid(order_id, 14)
    db.ensure_user(7, "buyer", "Покупатель")
    _ = db.get_order(order_id)

    text, kb = orders_screen(db, content, settings, 7)
    assert f"#{order_id}" in text
    assert "Оплачен" in text

    screen = order_detail_screen(db, content, settings, 7, order_id)
    assert screen is not None
    text, kb = screen
    assert f"Заказ #{order_id}" in text
    assert any("Прислать ссылки" in b.text for b in all_buttons(kb))
    assert all(len(b.callback_data.encode("utf-8")) <= 64 for b in all_buttons(kb) if b.callback_data)

    # Чужой заказ не открывается
    assert order_detail_screen(db, content, settings, 8, order_id) is None


def test_payment_pending_screen(db, content, settings):
    db.ensure_user(5, "buyer", "Покупатель")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(5, int(product["id"]))
    db.toggle_offer(5)
    order_id = db.create_order_from_cart(5, clear_cart=False, clear_offer=False)
    db.set_order_payment(order_id, "pay-123", "https://platega.example/pay")
    order = db.get_order(order_id)
    text, kb = payment_pending_screen(order, content)
    assert f"Заказ #{order_id}" in text
    buttons = all_buttons(kb)
    assert any(b.url == "https://platega.example/pay" for b in buttons if b.url)
    assert any(b.callback_data == f"order:check:{order_id}" for b in buttons)


def test_item_messages_escape_html_and_chunk(db, content, settings):
    db.ensure_user(9, "buyer", "Покупатель")
    category = db.get_categories_with_counts()[0]
    product_id = db.create_product(
        category_id=int(category["id"]),
        name="Тест <b>&",
        price_rub=0,
        install_url="https://example.com/install?a=1&b=2",
        instruction="Строка <script>alert(1)</script>\n" + ("Длинная строка инструкции\n" * 300),
        is_hit=False,
    )
    db.toggle_cart(9, product_id)
    db.toggle_offer(9)
    order_id = db.create_order_from_cart(9)
    order = db.get_order(order_id)
    item = db.get_order_items(order_id)[0]
    messages = build_item_messages(order_id, item, content, settings)
    assert len(messages) > 1
    first_text, first_kb = messages[0]
    assert "Тест &lt;b&gt;&amp;" in first_text
    assert "https://example.com/install?a=1&amp;b=2" in first_text
    assert any(b.callback_data == f"order:code:{order_id}" for b in all_buttons(first_kb))
    assert any(b.url == "https://example.com/install?a=1&b=2" for b in all_buttons(first_kb) if b.url)
    for text, _ in messages:
        assert len(text) <= 4096
    assert all("<script>" not in text for text, _ in messages)
    assert "Заказ" in summary_text(order, content)


def test_main_menu_legal_document_buttons(content):
    content.privacy_url = "https://smartappp.ru/privacy"
    content.terms_url = "https://smartappp.ru/terms"
    kb = main_inline_kb(content)
    buttons = all_buttons(kb)
    urls = {b.url: b.text for b in buttons if b.url}
    assert urls["https://smartappp.ru/privacy"] == "🔐 Политика конфиденциальности"
    assert urls["https://smartappp.ru/terms"] == "📄 Пользовательское соглашение"
