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
    assert len(kb.inline_keyboard[0]) == 1
    assert kb.inline_keyboard[0][0].text == "🛍 Каталог"
    assert kb.inline_keyboard[0][0].style == "success"
    assert all(len(row) > 1 for row in kb.inline_keyboard[1:])
    by_text = {b.text: b for b in buttons}
    assert by_text["🧺 Корзина"].style == "success"
    assert by_text["👤 Профиль"].style is None
    assert by_text["💬 Поддержка"].style == "danger"
    assert by_text["❓ Как это работает"].style is None
    assert by_text["📄 Публичная оферта"].style is None
    assert all(len(b.callback_data.encode("utf-8")) <= 64 for b in buttons if b.callback_data)


def test_inline_button_colors(db, content, settings):
    assert btn("🛍 Каталог", "catalog").style == "success"
    assert btn("🧺 Корзина", "cart").style == "success"
    assert btn("🛍 Каталог", "catalog", style="none").style is None
    assert btn("📱 Открыть QR / СБП", "pay").style == "success"
    assert btn("✖️ Отмена", "cancel").style == "danger"
    assert btn("1 / 3", "noop").style is None
    assert all(button.style == "primary" for button in all_buttons(summary_kb()))

    db.ensure_user(1, "tester", "Тест")
    product = db.list_products(active_only=True)[0]
    db.toggle_cart(1, int(product["id"]))
    _, kb = cart_screen(
        db,
        content,
        settings,
        1,
        payment_methods=[
            ("platega_qr", "📱 QR / СБП"),
            ("telegram_stars", "⭐ Звёзды Telegram"),
            ("cryptobot", "🪙 CryptoBot"),
        ],
    )
    buttons = {b.text: b for b in all_buttons(kb)}
    assert any(b.style == "danger" and b.text.startswith("❌ Убрать") for b in buttons.values())
    assert buttons["🏷 Ввести промокод"].style is None
    assert buttons["☐ Принимаю условия оферты"].style == "danger"
    assert buttons["📄 Читать Публичную оферту"].style is None
    assert buttons["📱 QR / СБП"].style == "success"
    assert buttons["⭐ Звёзды Telegram"].style is None
    assert buttons["🪙 CryptoBot"].style is None
    assert buttons["🛍 Каталог"].style == "success"
    assert buttons["🏠 Главное меню"].style == "primary"

    db.toggle_offer(1)
    _, kb = cart_screen(db, content, settings, 1)
    buttons = {b.text: b for b in all_buttons(kb)}
    assert buttons["✅ Условия оферты приняты"].style == "success"


def test_catalog_color_mapping_and_selection(db, content, settings):
    db.ensure_user(1, "tester", "Тест")
    _, kb = catalog_screen(db, content, settings, 1)
    buttons = all_buttons(kb)
    category_buttons = {
        b.callback_data: b for b in buttons if b.callback_data and b.callback_data.startswith("cat:")
    }
    categories = {int(c["id"]): c for c in db.get_categories_with_counts()}
    by_slug = {str(c["slug"]): b for cid, c in categories.items() for b in category_buttons.values() if f":{cid}:" in b.callback_data}
    assert by_slug["banks"].text.startswith("🟡")
    assert by_slug["banks"].style is None
    assert by_slug["russian"].style == "success"
    assert by_slug["foreign"].text.startswith("🟣")
    assert by_slug["foreign"].style is None

    russian = next(c for c in categories.values() if c["slug"] == "russian")
    _, kb = category_screen(db, content, settings, 1, int(russian["id"]), 1)
    products = {str(p["sku"]): p for p in db.list_products(int(russian["id"]), active_only=True)}
    toggle_buttons = {
        b.callback_data: b for b in all_buttons(kb) if b.callback_data and b.callback_data.startswith("toggle:")
    }
    styles = {
        sku: toggle_buttons[f"toggle:{int(products[sku]['id'])}:{int(russian['id'])}:1"]
        for sku in ("max", "vk", "ok", "avito", "mailru")
        if sku in products
    }
    assert styles["max"].text.startswith("🟣")
    assert styles["max"].style is None
    assert styles["vk"].style == "primary"
    assert styles["ok"].text.startswith("🟠")
    assert styles["ok"].style is None
    assert styles["avito"].style == "success"
    assert styles["mailru"].text.startswith("⚪")
    assert styles["mailru"].style is None
    assert any(b.style == "success" for sku, b in styles.items() if sku not in ("max", "vk", "ok", "mailru"))

    db.toggle_cart(1, int(products["max"]["id"]))
    _, kb = category_screen(db, content, settings, 1, int(russian["id"]), 1)
    max_button = next(
        b for b in all_buttons(kb)
        if b.callback_data == f"toggle:{int(products['max']['id'])}:{int(russian['id'])}:1"
    )
    assert max_button.style == "success"
    assert max_button.text.startswith("✅")

    banks = next(c for c in categories.values() if c["slug"] == "banks")
    _, kb = category_screen(db, content, settings, 1, int(banks["id"]), 1)
    bank_products = {str(p["sku"]): p for p in db.list_products(int(banks["id"]), active_only=True)}
    bank_buttons = {
        b.callback_data: b for b in all_buttons(kb) if b.callback_data and b.callback_data.startswith("toggle:")
    }
    sber_btn = bank_buttons[f"toggle:{int(bank_products['sber']['id'])}:{int(banks['id'])}:1"]
    assert sber_btn.style == "success"
    other_bank = next(sku for sku in bank_products if sku != "sber")
    other_btn = bank_buttons[f"toggle:{int(bank_products[other_bank]['id'])}:{int(banks['id'])}:1"]
    assert other_btn.text.startswith("🟡")
    assert other_btn.style is None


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
