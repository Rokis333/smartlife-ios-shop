from __future__ import annotations

import math

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import Content, Settings
from db import Database
from payments import method_label
from utils import esc, format_dt, is_http_url, money, parse_iso, truncate, utcnow

SEP = "┈" * 14

STATUS_LABELS = {
    "pending": "⏳ Ожидает оплаты",
    "paid": "✅ Оплачен",
    "canceled": "✖️ Отменён",
}


def render_template(text: str, content: Content, settings: Settings | None = None) -> str:
    values = {
        "{brand}": esc(content.brand_name),
        "{tagline}": esc(content.tagline),
        "{support_hours}": esc(content.support_hours),
        "{link_ttl_hours}": str(settings.link_ttl_hours if settings else 24),
        "{support_days}": str(settings.support_days if settings else 14),
    }
    for key, value in values.items():
        text = text.replace(key, value)
    return text


def order_status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


BUTTON_STYLES = {"primary", "success", "danger"}


def _auto_button_style(text: str, callback_data: str | None = None) -> str | None:
    if callback_data == "noop":
        return None
    label = (text or "").lower()
    if any(
        marker in label
        for marker in (
            "❌",
            "✖️",
            "🧹",
            "очистить",
            "убрать",
            "удалить",
            "отменить",
            "отмена",
        )
    ):
        return "danger"
    if any(
        marker in label
        for marker in (
            "✅",
            "⭐",
            "оплат",
            "получ",
            "присл",
            "отправ",
            "ссылк",
            "открыть",
            "добавить",
            "готово",
            "подтверд",
            "принима",
            "установ",
            "qr",
            "cryptobot",
            "каталог",
            "корзина",
        )
    ):
        return "success"
    return "primary"


def btn(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    button_style = style if style is not None else _auto_button_style(text, callback_data)
    kwargs: dict = {"text": text}
    if button_style in BUTTON_STYLES:
        kwargs["style"] = button_style
    if url:
        kwargs["url"] = url
    else:
        kwargs["callback_data"] = callback_data
    return InlineKeyboardButton(**kwargs)


def price_label(price_rub: int) -> str:
    return "бесплатно" if int(price_rub) == 0 else money(price_rub)


# Telegram Bot API поддерживает только primary/success/danger/без цвета.
# Для остальных оттенков используем цветной эмодзи-маркер и бесцветную кнопку.
CATEGORY_COLOR_CONFIG = {
    "banks": ("none", "🟡"),
    "russian": ("success", ""),
    "foreign": ("none", "🟣"),
}

PRODUCT_COLOR_CONFIG = {
    "max": ("none", "🟣"),
    "sber": ("success", ""),
    "vk": ("primary", ""),
    "ok": ("none", "🟠"),
    "avito": ("success", ""),
    "mailru": ("none", "⚪"),
}

PAYMENT_BUTTON_STYLES = {
    "platega_qr": "success",
    "platega_card": "success",
    "telegram_stars": "none",
    "cryptobot": "none",
    "free": "success",
}


def category_color(slug: str, title: str = "") -> tuple[str, str]:
    key = (slug or "").strip().lower()
    if key in CATEGORY_COLOR_CONFIG:
        return CATEGORY_COLOR_CONFIG[key]
    label = (title or "").lower()
    if "банк" in label:
        return "none", "🟡"
    if "росси" in label:
        return "success", ""
    if "зарубеж" in label:
        return "none", "🟣"
    return "primary", ""


def product_color(sku: str, category_slug: str) -> tuple[str, str]:
    key = (sku or "").strip().lower()
    if key in PRODUCT_COLOR_CONFIG:
        return PRODUCT_COLOR_CONFIG[key]
    return category_color(category_slug)


def product_button(
    product,
    callback_data: str,
    category_slug: str,
    in_cart: bool,
) -> InlineKeyboardButton:
    if in_cart:
        style = "success"
        label = f"✅ {truncate(product['name'], 40)} · {price_label(product['price_rub'])}"
    else:
        style, prefix = product_color(str(product["sku"] or ""), category_slug)
        color_prefix = f"{prefix} " if prefix else ""
        label = (
            f"{color_prefix}{truncate(product['name'], 40)} · "
            f"{price_label(product['price_rub'])}"
        )
    return btn(label, callback_data, style=style)


def main_inline_kb(content: Content) -> InlineKeyboardMarkup:
    rows = [
        [btn("🛍 Каталог", "catalog", style="success")],
        [
            btn("🧺 Корзина", "cart", style="success"),
            btn("👤 Профиль", "profile", style="none"),
            btn("💬 Поддержка", "support", style="danger"),
        ],
        [
            btn("❓ Как это работает", "how", style="none"),
            btn("📄 Публичная оферта", "offer", style="none"),
        ],
    ]
    if is_http_url(content.site_url):
        rows.append([btn("🌐 Сайт", url=content.site_url.strip(), style="none")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cart_button(db: Database, user_id: int) -> InlineKeyboardButton:
    totals = db.calc_cart(user_id)
    if totals.count:
        return btn(
            f"🧺 Корзина ({totals.count}) · {money(totals.total)}",
            "cart",
            style="success",
        )
    return btn("🧺 Корзина", "cart", style="success")


def catalog_screen(db: Database, content: Content, settings: Settings, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    hits = db.list_hits(limit=4)
    all_categories = db.get_categories_with_counts()
    categories = [c for c in all_categories if int(c["product_count"]) > 0]
    category_slugs = {int(c["id"]): str(c["slug"] or "") for c in all_categories}
    cart_ids = db.get_cart_product_ids(user_id)
    lines = [
        "🛍 <b>Каталог приложений</b>",
        SEP,
        "Хиты — то, что выбирают чаще всего. Нажмите на приложение, чтобы добавить или убрать его из корзины.",
        "Ниже — разделы каталога.",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    if not hits and not categories:
        lines = ["🛍 <b>Каталог</b>", SEP, "Каталог пока пуст. Загляните позже."]
        rows.append([btn("🏠 Главное меню", "menu")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)
    for product in hits:
        rows.append(
            [
                product_button(
                    product,
                    f"toggle:{int(product['id'])}:0:0",
                    category_slugs.get(int(product["category_id"]), ""),
                    int(product["id"]) in cart_ids,
                )
            ]
        )
    for category in categories:
        emoji = (category["emoji"] or "").strip()
        title = truncate(category["title"], 30)
        style, prefix = category_color(str(category["slug"] or ""), str(category["title"] or ""))
        color_prefix = f"{prefix} " if prefix else ""
        label = f"{color_prefix}{emoji + ' ' if emoji else ''}{title} ({int(category['product_count'])})"
        rows.append([btn(label, f"cat:{int(category['id'])}:1", style=style)])
    rows.append([cart_button(db, user_id), btn("🏠 Главное меню", "menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def category_screen(
    db: Database,
    content: Content,
    settings: Settings,
    user_id: int,
    category_id: int,
    page: int = 1,
    per_page: int = 8,
) -> tuple[str, InlineKeyboardMarkup] | None:
    category = db.get_category(category_id)
    if not category:
        return None
    total = db.count_products(category_id)
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, int(page)), pages)
    products = db.list_products(category_id, limit=per_page, offset=(page - 1) * per_page)
    cart_ids = db.get_cart_product_ids(user_id)
    emoji = (category["emoji"] or "").strip()
    lines = [
        f"{emoji + ' ' if emoji else ''}<b>{esc(category['title'])}</b>",
        SEP,
        f"{total} приложений · страница {page} из {pages}" if total else "Пока нет приложений",
    ]
    if products:
        lines += [
            "",
            "Нажмите на приложение, чтобы добавить его в корзину. Повторное нажатие убирает. ✅ — уже в корзине.",
        ]
    rows: list[list[InlineKeyboardButton]] = []
    category_slug = str(category["slug"] or "")
    for product in products:
        rows.append(
            [
                product_button(
                    product,
                    f"toggle:{int(product['id'])}:{category_id}:{page}",
                    category_slug,
                    int(product["id"]) in cart_ids,
                )
            ]
        )
    if pages > 1:
        pagination: list[InlineKeyboardButton] = []
        if page > 1:
            pagination.append(btn("‹ Назад", f"cat:{category_id}:{page - 1}"))
        pagination.append(btn(f"{page} / {pages}", "noop"))
        if page < pages:
            pagination.append(btn("Вперёд ›", f"cat:{category_id}:{page + 1}"))
        rows.append(pagination)
    rows.append([cart_button(db, user_id), btn("📂 Разделы", "catalog")])
    rows.append([btn("🏠 Главное меню", "menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def cart_screen(
    db: Database,
    content: Content,
    settings: Settings,
    user_id: int,
    payment_methods: list[tuple[str, str]] | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    totals = db.calc_cart(user_id)
    if totals.is_empty:
        text = (
            "🧺 <b>Корзина пуста</b>\n\n"
            "Откройте каталог и добавьте приложения — оформление займёт меньше минуты."
        )
        rows = [[btn("🛍 Открыть каталог", "catalog"), btn("🏠 Главное меню", "menu")]]
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    accepted = db.is_offer_accepted(user_id)
    lines = ["🧺 <b>Корзина</b>", SEP]
    for item in totals.items:
        lines.append(f"• {esc(item['name'])} — {money(item['price_rub'])}")
    lines.append(SEP)
    lines.append(f"Сумма: {money(totals.subtotal)}")
    if totals.global_percent:
        lines.append(f"Общая скидка: −{totals.global_percent}%")
    if totals.bulk_percent:
        lines.append(
            f"Оптовая скидка (от {totals.bulk_min_items} шт): −{totals.bulk_percent}%"
        )
    if totals.promo_percent:
        lines.append(f"Промокод «{esc(totals.promo_code)}»: −{totals.promo_percent}%")
    if totals.discount:
        lines.append(f"Скидка итого: −{money(totals.discount)}")
    lines.append(f"<b>К оплате: {money(totals.total)}</b>")
    lines.append("")
    if accepted:
        lines.append("✅ Условия Публичной оферты приняты.")
    else:
        lines.append("Чтобы оплатить, примите условия Публичной оферты.")

    rows: list[list[InlineKeyboardButton]] = []
    for item in totals.items:
        rows.append(
            [btn(f"❌ Убрать: {truncate(item['name'], 34)}", f"cart:del:{int(item['id'])}")]
        )
    promo_label = (
        f"🏷 Промокод: {esc(totals.promo_code)} (−{totals.promo_percent}%)"
        if totals.promo_percent
        else "🏷 Ввести промокод"
    )
    rows.append([btn(promo_label, "cart:promo", style="none")])
    rows.append(
        [
            btn(
                "✅ Условия оферты приняты" if accepted else "☐ Принимаю условия оферты",
                "cart:offer",
                style="success" if accepted else "danger",
            )
        ]
    )
    rows.append([btn("📄 Читать Публичную оферту", "offer", style="none")])
    if payment_methods is None:
        pay_label = (
            f"💳 Оплатить {money(totals.total)}" if totals.total > 0 else "✅ Получить бесплатно"
        )
        payment_methods = [("platega_card", pay_label)]
    for method, label in payment_methods:
        rows.append(
            [
                btn(
                    label,
                    f"cart:pay:{method}",
                    style=PAYMENT_BUTTON_STYLES.get(method, "primary"),
                )
            ]
        )
    rows.append([btn("🛍 Каталог", "catalog"), btn("🧹 Очистить", "cart:clear")])
    rows.append([btn("🏠 Главное меню", "menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def profile_screen(
    db: Database, content: Content, settings: Settings, user_id: int, display_name: str
) -> tuple[str, InlineKeyboardMarkup]:
    stats = db.get_user_stats(user_id)
    promo = db.get_active_promo_for_user(user_id)
    promo_text = (
        f"«{esc(promo['code'])}» (−{int(promo['percent'])}%)"
        if promo
        else "не применён"
    )
    lines = [
        "👤 <b>Профиль</b>",
        SEP,
        f"ID: <code>{int(user_id)}</code>",
        f"Имя: {esc(display_name)}",
        SEP,
        "<b>Покупки</b>",
        f"Оплаченных заказов: {stats['paid_orders']}",
        f"Потрачено: {money(stats['spent'])}",
        f"Активных ссылок на установку: {stats['active_links']}",
        SEP,
        f"Промокод: {promo_text}",
    ]
    rows = [
        [btn("📦 Мои заказы", "orders")],
        [
            btn("🏷 Промокод", "cart:promo", style="none"),
            btn("📄 Публичная оферта", "offer", style="none"),
        ],
        [btn("🛍 Каталог", "catalog"), btn("🏠 Главное меню", "menu")],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def orders_screen(
    db: Database, content: Content, settings: Settings, user_id: int, page: int = 1, per_page: int = 8
) -> tuple[str, InlineKeyboardMarkup]:
    total = db.count_user_orders(user_id)
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, int(page)), pages)
    orders = db.get_user_orders(user_id, limit=per_page, offset=(page - 1) * per_page)
    if not orders:
        text = "📦 <b>Мои заказы</b>\n\nЗаказов пока нет. Откройте каталог и выберите приложения."
        rows = [[btn("🛍 Открыть каталог", "catalog"), btn("🏠 Главное меню", "menu")]]
        return text, InlineKeyboardMarkup(inline_keyboard=rows)
    lines = ["📦 <b>Мои заказы</b>", SEP]
    rows: list[list[InlineKeyboardButton]] = []
    for order in orders:
        status = order_status_label(order["status"])
        lines.append(
            f"#{int(order['id'])} · {status} · {money(order['total'])} · {format_dt(order['created_at'])}"
        )
        rows.append(
            [
                btn(
                    f"#{int(order['id'])} · {status} · {money(order['total'])}",
                    f"order:{int(order['id'])}",
                )
            ]
        )
    if pages > 1:
        pagination: list[InlineKeyboardButton] = []
        if page > 1:
            pagination.append(btn("‹ Назад", f"orders:{page - 1}"))
        pagination.append(btn(f"{page} / {pages}", "noop"))
        if page < pages:
            pagination.append(btn("Вперёд ›", f"orders:{page + 1}"))
        rows.append(pagination)
    rows.append([btn("👤 Профиль", "profile"), btn("🏠 Главное меню", "menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def order_detail_screen(
    db: Database, content: Content, settings: Settings, user_id: int, order_id: int
) -> tuple[str, InlineKeyboardMarkup] | None:
    order = db.get_order(order_id)
    if not order or int(order["user_id"]) != int(user_id):
        return None
    items = db.get_order_items(order_id)
    status = order["status"]
    provider = (order["payment_provider"] or "") if "payment_provider" in order.keys() else ""
    lines = [
        f"🧾 <b>Заказ #{int(order['id'])}</b>",
        SEP,
        f"Статус: {order_status_label(status)}",
        f"Создан: {format_dt(order['created_at'])}",
    ]
    if provider:
        lines.append(f"Способ оплаты: {esc(method_label(provider))}")
    if order["paid_at"]:
        lines.append(f"Оплачен: {format_dt(order['paid_at'])}")
    if order["support_until"] and status == "paid":
        lines.append(f"Поддержка до: {format_dt(order['support_until'])}")
    lines += ["", "<b>Состав заказа</b>"]
    for item in items:
        lines.append(f"• {esc(item['name'])} — {money(item['price_rub'])}")
    if int(order["discount"]) > 0:
        promo = f" «{esc(order['promo_code'])}»" if order["promo_code"] else ""
        lines.append(f"Скидка по промокоду{promo}: −{money(order['discount'])}")
    lines.append(f"<b>Итого: {money(order['total'])}</b>")

    rows: list[list[InlineKeyboardButton]] = []
    if status == "pending":
        if provider == "telegram_stars":
            lines += ["", "Счёт на оплату звёздами отправлен в этот чат. После оплаты ссылки придут автоматически."]
            rows.append(
                [
                    btn(
                        "⭐ Оплатить звёздами",
                        f"order:stars:{int(order['id'])}",
                        style="none",
                    )
                ]
            )
        else:
            lines += ["", "После оплаты бот пришлёт ссылки на установку и инструкции."]
            if order["payment_url"]:
                label = "📱 Открыть QR / СБП" if provider == "platega_qr" else "💳 Перейти к оплате"
                rows.append(
                    [
                        btn(
                            label,
                            url=str(order["payment_url"]),
                            style=PAYMENT_BUTTON_STYLES.get(provider, "primary"),
                        )
                    ]
                )
            rows.append([btn("🔄 Я оплатил(а) — проверить", f"order:check:{int(order['id'])}")])
    elif status == "paid":
        support_until = parse_iso(order["support_until"])
        if support_until and support_until >= utcnow():
            rows.append([btn("📤 Прислать ссылки ещё раз", f"order:links:{int(order['id'])}")])
        else:
            lines += ["", "Срок бесплатной поддержки истёк — напишите нам, постараемся помочь."]
        rows.append([btn("📨 Я отправил(а) код", f"order:code:{int(order['id'])}")])
    rows.append([btn("📦 Мои заказы", "orders"), btn("🏠 Главное меню", "menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def payment_pending_screen(order, content: Content) -> tuple[str, InlineKeyboardMarkup]:
    provider = (order["payment_provider"] or "") if "payment_provider" in order.keys() else ""
    label = method_label(provider) if provider else ""
    method_line = f"Способ оплаты: <b>{esc(label)}</b>\n" if label else ""
    text = (
        f"🧾 <b>Заказ #{int(order['id'])} создан</b>\n"
        f"{SEP}\n"
        f"{method_line}"
        f"К оплате: <b>{money(order['total'])}</b>\n\n"
        "Нажмите кнопку оплаты ниже. После оплаты бот сам пришлёт ссылки и инструкции — "
        "или нажмите «Я оплатил(а)»."
    )
    rows: list[list[InlineKeyboardButton]] = []
    if order["payment_url"]:
        if provider == "platega_qr":
            label_btn = f"📱 Открыть QR / СБП · {money(order['total'])}"
        elif provider == "cryptobot":
            label_btn = f"🪙 Оплатить в CryptoBot · {money(order['total'])}"
        else:
            label_btn = f"💳 Перейти к оплате · {money(order['total'])}"
        rows.append(
            [
                btn(
                    label_btn,
                    url=str(order["payment_url"]),
                    style=PAYMENT_BUTTON_STYLES.get(provider, "primary"),
                )
            ]
        )
    rows.append([btn("🔄 Я оплатил(а)", f"order:check:{int(order['id'])}")])
    rows.append([btn("📦 Мои заказы", "orders"), btn("🏠 Главное меню", "menu")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
