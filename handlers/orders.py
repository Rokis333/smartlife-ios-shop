from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message, PreCheckoutQuery

from config import Content, Settings
from db import Database
from handlers.common import edit_screen
from screens import (
    btn,
    order_detail_screen,
    orders_screen,
    profile_screen,
)
from services import activate_order, send_order_links, send_stars_invoice
from utils import esc, parse_iso, utcnow

log = logging.getLogger(__name__)


def build_orders_router(db: Database, settings: Settings, content: Content) -> Router:
    router = Router(name="orders")

    # ---------- Telegram Stars ----------

    @router.pre_checkout_query()
    async def pre_checkout_stars(query: PreCheckoutQuery) -> None:
        payload = (query.invoice_payload or "").strip()
        if not payload.startswith("stars:"):
            await query.answer(ok=False, error_message="Неизвестный счёт")
            return
        try:
            order_id = int(payload.split(":", 1)[1])
        except (ValueError, IndexError):
            await query.answer(ok=False, error_message="Неизвестный счёт")
            return
        order = db.get_order(order_id)
        if (
            not order
            or int(order["user_id"]) != int(query.from_user.id)
            or order["status"] != "pending"
        ):
            await query.answer(ok=False, error_message="Заказ уже оплачен или не найден")
            return
        await query.answer(ok=True)

    @router.message(F.successful_payment)
    async def successful_payment(message: Message) -> None:
        payment = message.successful_payment
        payload = (getattr(payment, "invoice_payload", "") or "").strip() if payment else ""
        if not payload.startswith("stars:"):
            return
        try:
            order_id = int(payload.split(":", 1)[1])
        except (ValueError, IndexError):
            log.warning("Bad stars payload: %s", payload)
            return
        order = db.get_order(order_id)
        if not order or int(order["user_id"]) != int(message.from_user.id):
            log.warning("Stars payment for foreign or missing order #%s", order_id)
            return
        if order["status"] != "pending":
            return
        charge_id = str(getattr(payment, "telegram_payment_charge_id", "") or "stars")
        await activate_order(
            message.bot, db, settings, content, order_id, payment_id=charge_id
        )

    @router.callback_query(F.data.startswith("order:stars:"))
    async def cb_order_stars(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        user_id = callback.from_user.id
        order = db.get_order(order_id)
        if not order or int(order["user_id"]) != user_id:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        if order["status"] != "pending" or (order["payment_provider"] or "") != "telegram_stars":
            await callback.answer("Заказ уже оплачен или этот способ недоступен", show_alert=True)
            screen = order_detail_screen(db, content, settings, user_id, order_id)
            if screen:
                await edit_screen(callback, screen[0], screen[1])
            return
        try:
            await send_stars_invoice(callback.bot, db, settings, content, order)
        except Exception:
            log.exception("Stars invoice resend failed for order #%s", order_id)
            await callback.answer("Не удалось выставить счёт в звёздах.", show_alert=True)
            return
        await callback.answer("Счёт на оплату звёздами отправлен в этот чат.")

    @router.callback_query(F.data == "profile")
    async def cb_profile(callback: CallbackQuery) -> None:
        await callback.answer()
        name = callback.from_user.full_name or callback.from_user.first_name or "—"
        text, kb = profile_screen(db, content, settings, callback.from_user.id, name)
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "orders")
    async def cb_orders(callback: CallbackQuery) -> None:
        await callback.answer()
        text, kb = orders_screen(db, content, settings, callback.from_user.id, 1)
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("orders:"))
    async def cb_orders_page(callback: CallbackQuery) -> None:
        try:
            page = int(callback.data.split(":")[1])
        except (ValueError, IndexError):
            page = 1
        await callback.answer()
        text, kb = orders_screen(db, content, settings, callback.from_user.id, page)
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("order:links:"))
    async def cb_order_links(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        user_id = callback.from_user.id
        order = db.get_order(order_id)
        if not order or int(order["user_id"]) != user_id:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        if order["status"] != "paid":
            await callback.answer("Заказ ещё не оплачен", show_alert=True)
            return
        support_until = parse_iso(order["support_until"])
        if not support_until or support_until < utcnow():
            await callback.answer(
                "Срок бесплатной поддержки истёк — напишите нам, постараемся помочь.",
                show_alert=True,
            )
            return
        try:
            sent = await send_order_links(callback.bot, db, settings, content, order_id)
        except Exception:
            log.exception("Failed to resend links for order #%s", order_id)
            await callback.answer("Не удалось отправить ссылки. Попробуйте позже.", show_alert=True)
            return
        if sent:
            await callback.answer("Ссылки отправлены")
            await callback.message.answer(
                f"📤 Ссылки и инструкции по заказу #{order_id} отправлены — проверьте сообщения выше."
            )
        else:
            await callback.answer("Не удалось отправить ссылки", show_alert=True)

    @router.callback_query(F.data.startswith("order:code:"))
    async def cb_order_code(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        user_id = callback.from_user.id
        order = db.get_order(order_id)
        if not order or int(order["user_id"]) != user_id:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        if order["status"] != "paid":
            await callback.answer("Заказ ещё не оплачен", show_alert=True)
            return
        if not db.add_code_request(order_id, user_id):
            await callback.answer(
                "Слишком много запросов по этому заказу. Попробуйте позже или напишите в поддержку.",
                show_alert=True,
            )
            return
        if not settings.admin_ids:
            await callback.answer(
                "Запрос принят, но поддержка пока не настроена. Напишите нам позже.",
                show_alert=True,
            )
            return
        user = callback.from_user
        items = db.get_order_items(order_id)
        names = ", ".join(str(item["name"]) for item in items)
        text = (
            f"🔐 <b>Запрос кода подтверждения</b>\n"
            f"Заказ: #{order_id}\n"
            f"Приложения: {esc(names)}\n"
            f"Пользователь: {esc(user.full_name or '—')} (@{esc(user.username or '—')}, id <code>{user.id}</code>)"
        )
        sent_any = False
        for admin_id in settings.admin_ids:
            try:
                await callback.bot.send_message(admin_id, text)
                sent_any = True
            except Exception:
                log.exception("Could not notify admin %s about code request", admin_id)
        if not sent_any:
            await callback.answer(
                "Не удалось передать запрос. Напишите в поддержку напрямую.", show_alert=True
            )
            return
        await callback.answer("Запрос отправлен в поддержку")
        await callback.message.answer(
            f"📨 Запрос на код по заказу #{order_id} отправлен. "
            "Поддержка пришлёт код в этот чат в рабочее время."
        )

    @router.callback_query(F.data.startswith("order:"))
    async def cb_order_detail(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[1])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        screen = order_detail_screen(db, content, settings, callback.from_user.id, order_id)
        if not screen:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        await callback.answer()
        await edit_screen(callback, screen[0], screen[1])

    return router
