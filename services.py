from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    LinkPreviewOptions,
)

from config import Content, Settings, WARNING_PHOTO
from db import Database
from payments import stars_for_rub
from screens import SEP, render_template
from utils import chunk_text, esc, is_http_url, money

log = logging.getLogger(__name__)


def _no_preview() -> LinkPreviewOptions:
    return LinkPreviewOptions(is_disabled=True)


def summary_text(order, content: Content) -> str:
    lines = [
        f"✅ <b>Заказ #{int(order['id'])} оплачен</b>",
        SEP,
        f"Сумма: <b>{money(order['total'])}</b>",
    ]
    if int(order["discount"]) > 0:
        lines.append(f"Скидка по промокоду: −{money(order['discount'])}")
    lines += [
        "",
        "Ссылки на установку и инструкции — в сообщениях ниже.",
        "Если приложение попросит код подтверждения, нажмите «Я отправил(а) код» под карточкой приложения.",
    ]
    return "\n".join(lines)


def summary_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📦 Мои заказы", callback_data="orders", style="primary"),
                InlineKeyboardButton(text="🛍 Каталог", callback_data="catalog", style="primary"),
            ],
            [InlineKeyboardButton(text="💬 Поддержка", callback_data="support", style="primary")],
        ]
    )


def build_item_messages(
    order_id: int, item: Any, content: Content, settings: Settings
) -> list[tuple[str, InlineKeyboardMarkup | None]]:
    name = esc(item["name"])
    version = esc(item["version"] or "")
    ios_min = esc(item["ios_min"] or "")
    note = esc(item["note"] or "")
    url = str(item["install_url"] or "").strip()
    has_url = is_http_url(url)

    lines = [f"📦 <b>{name}</b>" + (f" · {version}" if version else "")]
    if ios_min:
        lines.append("📱 " + ios_min)
    if note:
        lines.append("👀 " + note)
    lines += [SEP, "🔗 <b>Ссылка на установку</b>"]
    if has_url:
        lines.append(f"<code>{esc(url)}</code>")
    else:
        lines.append("⚠️ Ссылка пока не настроена. Напишите в поддержку.")
    top = "\n".join(lines)
    footer = render_template(content.delivery_note, content, settings)

    buttons: list[list[InlineKeyboardButton]] = []
    if has_url:
        buttons.append(
            [InlineKeyboardButton(text="⬇️ Открыть ссылку", url=url, style="success")]
        )
    buttons.append(
        [
            InlineKeyboardButton(
                text="📨 Я отправил(а) код",
                callback_data=f"order:code:{int(order_id)}",
                style="primary",
            )
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)

    instruction = str(item["instruction"] or "").strip()
    if not instruction:
        return [(top + "\n\n" + footer, kb)]
    if len(top) + len(instruction) + len(footer) + 70 <= 3600:
        text = top + "\n\n<b>Инструкция</b>\n" + esc(instruction) + "\n\n" + footer
        return [(text, kb)]

    messages: list[tuple[str, InlineKeyboardMarkup | None]] = [(top + "\n\n" + footer, kb)]
    for index, chunk in enumerate(chunk_text(instruction, 3300)):
        prefix = "<b>Инструкция</b>\n" if index == 0 else ""
        messages.append((prefix + esc(chunk), None))
    return messages


async def _send_order_items(
    bot: Bot, db: Database, settings: Settings, content: Content, order
) -> int:
    sent = 0
    for item in db.get_order_items(int(order["id"])):
        for text, kb in build_item_messages(int(order["id"]), item, content, settings):
            await bot.send_message(
                int(order["user_id"]),
                text,
                reply_markup=kb,
                link_preview_options=_no_preview(),
            )
            sent += 1
    return sent


def public_order_url(settings: Settings, token: str) -> str:
    return f"{settings.public_base_url}/payment/return?orderId={token}"


async def _send_order_page_message(
    bot: Bot,
    db: Database,
    settings: Settings,
    content: Content,
    order,
    *,
    paid_message: bool,
) -> int:
    order_id = int(order["id"])
    token = db.ensure_public_token(order_id)
    if not token or not settings.public_base_url:
        return 0
    items = db.get_order_items(order_id)
    names = ", ".join(str(item["name"]) for item in items) or "—"
    if paid_message:
        text = (
            f"✅ <b>Оплата получена. Заказ #{order_id}</b>\n"
            f"Приложения: {esc(names)}\n\n"
            "Откройте страницу заказа с того iPhone или iPad, куда ставим приложения — "
            "там кнопка установки, данные Apple ID и инструкция.\n"
            "Если Apple попросит код подтверждения — нажмите на странице «Я отправил(-а) код», "
            "мы передадим его в течение пары минут."
        )
    else:
        text = (
            f"📤 <b>Страница заказа #{order_id}</b>\n"
            f"Приложения: {esc(names)}\n\n"
            "Ссылка на установку и инструкция:"
        )
    url = public_order_url(settings, token)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📲 Открыть заказ и установить", url=url, style="success")],
            [
                InlineKeyboardButton(text="📦 Мои заказы", callback_data="orders", style="primary"),
                InlineKeyboardButton(text="🏠 Меню", callback_data="menu", style="primary"),
            ],
        ]
    )
    if paid_message:
        await bot.send_photo(
            chat_id=int(order["user_id"]),
            photo=FSInputFile(str(WARNING_PHOTO)),
            caption=text[:1024],
            reply_markup=kb,
        )
    else:
        await bot.send_message(
            int(order["user_id"]),
            text,
            reply_markup=kb,
            link_preview_options=_no_preview(),
        )
    return 1


async def deliver_paid_order(
    bot: Bot,
    db: Database,
    settings: Settings,
    content: Content,
    order_id: int,
    *,
    include_summary: bool = True,
) -> int:
    order = db.get_order(order_id)
    if not order or order["status"] != "paid":
        return 0
    if settings.public_base_url:
        return await _send_order_page_message(
            bot, db, settings, content, order, paid_message=True
        )
    sent = 0
    if include_summary:
        await bot.send_photo(
            chat_id=int(order["user_id"]),
            photo=FSInputFile(str(WARNING_PHOTO)),
            caption=summary_text(order, content)[:1024],
            reply_markup=summary_kb(),
        )
        sent += 1
    sent += await _send_order_items(bot, db, settings, content, order)
    return sent


async def activate_order(
    bot: Bot,
    db: Database,
    settings: Settings,
    content: Content,
    order_id: int,
    payment_id: str | None = None,
    *,
    allow_canceled: bool = False,
) -> bool:
    """Marks a pending order as paid (once) and sends links and instructions."""
    changed = db.mark_order_paid(
        order_id,
        settings.support_days,
        payment_id,
        allow_canceled=allow_canceled,
    )
    if not changed:
        return False
    order = db.get_order(order_id)
    if order:
        try:
            await deliver_paid_order(bot, db, settings, content, order_id, include_summary=True)
        except Exception:
            log.exception("Failed to deliver order #%s", order_id)
    return True


async def send_order_links(
    bot: Bot, db: Database, settings: Settings, content: Content, order_id: int
) -> int:
    order = db.get_order(order_id)
    if not order or order["status"] != "paid":
        return 0
    if settings.public_base_url:
        return await _send_order_page_message(
            bot, db, settings, content, order, paid_message=False
        )
    return await _send_order_items(bot, db, settings, content, order)


async def send_stars_invoice(
    bot: Bot, db: Database, settings: Settings, content: Content, order
) -> None:
    """Отправляет Telegram-счёт в звёздах (XTR) для заказа."""
    stars = stars_for_rub(settings.stars_per_rub, int(order["total"]))
    items = db.get_order_items(int(order["id"]))
    names = ", ".join(str(item["name"]) for item in items)
    description = f"{content.brand_name}: {names}"
    if len(description) > 255:
        description = description[:254] + "…"
    await bot.send_invoice(
        chat_id=int(order["user_id"]),
        title=f"Заказ #{int(order['id'])}",
        description=description,
        payload=f"stars:{int(order['id'])}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=f"Заказ #{int(order['id'])}", amount=stars)],
    )


async def refresh_order_payment(
    bot: Bot,
    db: Database,
    settings: Settings,
    content: Content,
    manager,
    order_id: int,
) -> str:
    """Проверяет удалённый платёж (Platega или CryptoBot) и активирует заказ при успехе."""
    order = db.get_order(order_id)
    if not order:
        return "missing"
    if order["status"] == "paid":
        return "paid"
    if order["status"] != "pending":
        return str(order["status"])
    provider = (order["payment_provider"] or "") if "payment_provider" in order.keys() else ""
    if provider == "telegram_stars" or not order["payment_id"] or manager is None:
        return "pending"
    status = await manager.check_order(order)
    if status == "paid":
        await activate_order(
            bot, db, settings, content, order_id, payment_id=str(order["payment_id"])
        )
        return "paid"
    if status == "canceled":
        db.cancel_order(order_id)
        return "canceled"
    return "pending"


async def payment_poller(
    bot: Bot,
    db: Database,
    settings: Settings,
    content: Content,
    manager,
) -> None:
    log.info("Payment poller started, interval=%ss", settings.payment_poll_interval)
    while True:
        try:
            for order in db.get_pending_payment_orders(max_age_hours=48):
                provider = (order["payment_provider"] or "") if "payment_provider" in order.keys() else ""
                if provider == "telegram_stars" or not order["payment_id"]:
                    continue
                try:
                    status = await manager.check_order(order)
                except Exception as exc:
                    log.warning("Payment check failed for order #%s: %s", order["id"], exc)
                    continue
                if status == "paid":
                    try:
                        await activate_order(
                            bot,
                            db,
                            settings,
                            content,
                            int(order["id"]),
                            payment_id=str(order["payment_id"]),
                        )
                    except Exception:
                        log.exception("Failed to activate order #%s", order["id"])
                elif status == "canceled":
                    db.cancel_order(int(order["id"]))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Payment poller iteration failed")
        await asyncio.sleep(settings.payment_poll_interval)
