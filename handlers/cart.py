from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from apple_accounts import account_for_cart_items
from config import Content, Settings
from db import Database
from handlers.common import MAIN_MENU_PHOTO, edit_screen, send_photo_screen
from payments import PaymentError, method_label, stars_for_rub
from screens import (
    SEP,
    btn,
    cart_screen,
    order_detail_screen,
    payment_pending_screen,
    render_template,
)
from services import activate_order, refresh_order_payment, send_stars_invoice
from utils import esc, money

log = logging.getLogger(__name__)


class PromoForm(StatesGroup):
    waiting_code = State()


def build_cart_router(
    db: Database, settings: Settings, content: Content, payment_manager=None
) -> Router:
    router = Router(name="cart")

    def screen_for(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
        totals = db.calc_cart(user_id)
        if totals.total == 0:
            methods = [("free", "✅ Получить бесплатно")]
        elif payment_manager is not None:
            methods = payment_manager.labels("telegram", totals.total)
        else:
            methods = None
        return cart_screen(db, content, settings, user_id, payment_methods=methods)

    async def show_cart(callback: CallbackQuery) -> None:
        text, kb = screen_for(callback.from_user.id)
        await edit_screen(callback, text, kb)

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        await state.clear()
        if current:
            await message.answer("Ввод отменён. Открыть меню — /start.")
        else:
            await message.answer("Сейчас нечего отменять. Открыть меню — /start.")

    @router.message(Command("cart"))
    async def cmd_cart(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = screen_for(message.from_user.id)
        await message.answer(text, reply_markup=kb)

    # ---------- cart callbacks ----------

    @router.callback_query(F.data == "cart")
    async def cb_cart(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_cart(callback)

    @router.callback_query(F.data == "cart:offer")
    async def cb_cart_offer(callback: CallbackQuery) -> None:
        accepted = db.toggle_offer(callback.from_user.id)
        await callback.answer("Условия оферты приняты" if accepted else "Отметка снята")
        await show_cart(callback)

    @router.callback_query(F.data == "cart:clear")
    async def cb_cart_clear(callback: CallbackQuery) -> None:
        db.clear_cart(callback.from_user.id)
        await callback.answer("Корзина очищена")
        await show_cart(callback)

    @router.callback_query(F.data.startswith("cart:del:"))
    async def cb_cart_del(callback: CallbackQuery) -> None:
        try:
            product_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        removed = db.remove_from_cart(callback.from_user.id, product_id)
        await callback.answer("Удалено из корзины" if removed else "Товара уже нет в корзине")
        await show_cart(callback)

    # ---------- promo code ----------

    @router.callback_query(F.data == "cart:promo")
    async def cb_cart_promo(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(PromoForm.waiting_code)
        await callback.answer()
        await callback.message.answer(
            "🏷 <b>Введите промокод</b>\n\n"
            "Отправьте код одним сообщением. Чтобы отменить ввод — /cancel.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[btn("✖️ Отмена", "promo:cancel")]]
            ),
        )

    @router.callback_query(F.data == "promo:cancel")
    async def cb_promo_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer("Отменено")
        await edit_screen(
            callback,
            "Ввод промокода отменён.",
            InlineKeyboardMarkup(
                inline_keyboard=[[btn("🧺 Корзина", "cart"), btn("🏠 Главное меню", "menu")]]
            ),
        )

    @router.message(StateFilter(PromoForm.waiting_code), F.text)
    async def msg_promo_code(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if text.startswith("/"):
            await state.clear()
            if text.split()[0].lstrip("/").split("@")[0].lower() == "start":
                from screens import main_inline_kb

                await send_photo_screen(
                    message,
                    MAIN_MENU_PHOTO,
                    render_template(content.start_text, content, settings),
                    main_inline_kb(content),
                )
            else:
                await message.answer("Ввод промокода отменён. Открыть меню — /start.")
            return
        code = " ".join(text.split()).upper()
        if not code or len(code) > 40:
            await message.answer("Некорректный промокод. Попробуйте ещё раз или отправьте /cancel.")
            return
        promo = db.get_promo(code)
        if not promo or not promo["is_active"]:
            await message.answer("Промокод не найден или неактивен. Попробуйте другой или /cancel.")
            return
        if promo["max_uses"] is not None and int(promo["used_count"]) >= int(promo["max_uses"]):
            await message.answer("Лимит использований этого промокода исчерпан. Попробуйте другой или /cancel.")
            return
        db.set_user_promo(message.from_user.id, str(promo["code"]))
        await state.clear()
        await message.answer(
            f"✅ Промокод «{esc(promo['code'])}» применён: скидка {int(promo['percent'])}%."
        )
        screen_text, kb = screen_for(message.from_user.id)
        await message.answer(screen_text, reply_markup=kb)

    # ---------- checkout ----------

    @router.callback_query(F.data.startswith("cart:pay:"))
    async def cb_cart_pay(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        parts = (callback.data or "").split(":", 2)
        method = parts[2].strip().lower() if len(parts) == 3 else ""
        user_id = callback.from_user.id
        totals = db.calc_cart(user_id)
        if totals.is_empty:
            await callback.answer("Корзина пуста", show_alert=True)
            await show_cart(callback)
            return
        if not db.is_offer_accepted(user_id):
            await callback.answer("Сначала примите условия Публичной оферты", show_alert=True)
            return

        bot: Bot = callback.bot  # type: ignore[assignment]
        accounts_map = account_for_cart_items(totals.items, settings)

        if totals.total == 0 or settings.payment_mode == "demo":
            try:
                order_ids = db.create_orders_by_apple_account(
                    user_id,
                    accounts_map,
                    clear_cart=True,
                    clear_offer=True,
                    platform="telegram",
                )
            except ValueError:
                await callback.answer("Корзина пуста", show_alert=True)
                await show_cart(callback)
                return
            provider = method if totals.total > 0 else "free"
            payment_id = "demo" if settings.payment_mode == "demo" and totals.total > 0 else None
            paid_orders = []
            for order_id in order_ids:
                db.set_order_payment(order_id, None, None, provider=provider)
                await activate_order(bot, db, settings, content, order_id, payment_id=payment_id)
                updated = db.get_order(order_id)
                if updated and updated["status"] == "paid":
                    paid_orders.append(updated)
            if paid_orders:
                label = method_label(provider) if provider != "free" else "бесплатно"
                if len(paid_orders) == 1:
                    order = paid_orders[0]
                    text = (
                        f"✅ <b>Заказ #{int(order['id'])} оплачен</b>\n{SEP}\n"
                        f"Сумма: <b>{money(order['total'])}</b>\n"
                        f"Способ: {esc(label)}\n\n"
                        "Ссылки на установку и инструкции отправлены сообщениями ниже."
                    )
                else:
                    numbers = ", ".join(f"#{int(order['id'])}" for order in paid_orders)
                    text = (
                        f"✅ <b>Оплачено заказов: {len(paid_orders)}</b>\n{SEP}\n"
                        f"Заказы: {numbers} (разделены по Apple ID)\n"
                        f"Сумма: <b>{money(sum(int(order['total']) for order in paid_orders))}</b>\n"
                        f"Способ: {esc(label)}\n\n"
                        "Для каждого заказа отправлено отдельное сообщение со ссылкой на установку."
                    )
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [btn("📦 Мои заказы", "orders"), btn("🛍 Каталог", "catalog")],
                        [btn("🏠 Главное меню", "menu")],
                    ]
                )
            else:
                screen = (
                    order_detail_screen(db, content, settings, user_id, order_ids[-1])
                    if order_ids
                    else None
                )
                text, kb = screen if screen else screen_for(user_id)
            await callback.answer()
            await edit_screen(callback, text, kb)
            return

        if totals.total > 0 and (
            payment_manager is None or method not in payment_manager.available_methods("telegram")
        ):
            await callback.answer("Этот способ оплаты сейчас недоступен", show_alert=True)
            return

        if method == "telegram_stars":
            try:
                order_ids = db.create_orders_by_apple_account(
                    user_id,
                    accounts_map,
                    clear_cart=False,
                    clear_offer=False,
                    platform="telegram",
                )
            except ValueError:
                await callback.answer("Корзина пуста", show_alert=True)
                await show_cart(callback)
                return
            created_orders = []
            try:
                for order_id in order_ids:
                    db.set_order_payment(order_id, None, None, provider="telegram_stars")
                    order = db.get_order(order_id)
                    if not order:
                        raise RuntimeError(f"Order #{order_id} not found")
                    await send_stars_invoice(bot, db, settings, content, order)
                    created_orders.append(order)
            except Exception as exc:
                log.warning("Stars invoice failed: %s", exc)
                for order_id in order_ids:
                    db.cancel_order(order_id)
                await callback.answer(
                    "Не удалось выставить счёт в звёздах. Попробуйте позже.", show_alert=True
                )
                await show_cart(callback)
                return
            db.clear_cart(user_id)
            db.clear_offer(user_id)
            if len(created_orders) == 1:
                order = created_orders[0]
                stars = stars_for_rub(settings.stars_per_rub, int(order["total"]))
                text = (
                    f"⭐ <b>Счёт на оплату звёздами отправлен</b>\n{SEP}\n"
                    f"Заказ #{int(order['id'])}\nК оплате: <b>{stars} ⭐</b>\n\n"
                    "После оплаты в Telegram бот пришлёт ссылки и инструкции автоматически."
                )
            else:
                total_stars = sum(
                    stars_for_rub(settings.stars_per_rub, int(order["total"]))
                    for order in created_orders
                )
                numbers = ", ".join(f"#{int(order['id'])}" for order in created_orders)
                text = (
                    f"⭐ <b>Счета на оплату звёздами отправлены</b>\n{SEP}\n"
                    f"Заказы: {numbers} (разделены по Apple ID)\n"
                    f"Всего к оплате: <b>{total_stars} ⭐</b>\n\n"
                    "Оплатите каждый счёт отдельно. После оплаты бот пришлёт ссылки и инструкции автоматически."
                )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [btn("📦 Мои заказы", "orders"), btn("🏠 Главное меню", "menu")]
                ]
            )
            await callback.answer()
            await edit_screen(callback, text, kb)
            return

        if payment_manager is None:
            await callback.answer("Оплата временно недоступна", show_alert=True)
            return

        try:
            order_ids = db.create_orders_by_apple_account(
                user_id,
                accounts_map,
                clear_cart=False,
                clear_offer=False,
                platform="telegram",
            )
        except ValueError:
            await callback.answer("Корзина пуста", show_alert=True)
            await show_cart(callback)
            return

        try:
            me = await bot.get_me()
            results: list[tuple[int, str, str]] = []
            for order_id in order_ids:
                db.set_order_payment(order_id, None, None, provider=method)
                order = db.get_order(order_id)
                if not order:
                    raise PaymentError(f"Заказ #{order_id} не найден")
                return_url = f"https://t.me/{me.username}?start=order_{order_id}"
                payment_id, payment_url = await payment_manager.create_payment(
                    method, order, return_url
                )
                if not payment_id:
                    raise PaymentError("Платёжная система не вернула идентификатор платежа")
                db.set_order_payment(order_id, payment_id, payment_url or None)
                results.append((order_id, str(payment_id), payment_url or ""))
            db.clear_cart(user_id)
            db.clear_offer(user_id)
        except PaymentError as exc:
            log.warning("Payment creation failed: %s", exc)
            for order_id in order_ids:
                db.cancel_order(order_id)
            await callback.answer(
                "Не удалось создать платёж. Попробуйте ещё раз чуть позже.", show_alert=True
            )
            await show_cart(callback)
            return
        except Exception:
            log.exception("Unexpected error while creating payment")
            for order_id in order_ids:
                db.cancel_order(order_id)
            await callback.answer(
                "Не удалось создать платёж. Попробуйте ещё раз чуть позже.", show_alert=True
            )
            await show_cart(callback)
            return

        if len(results) == 1:
            order_id, payment_id, payment_url = results[0]
            updated = db.get_order(order_id)
            if payment_url:
                text, kb = payment_pending_screen(updated, content)
            else:
                await activate_order(bot, db, settings, content, order_id, payment_id=payment_id)
                screen = order_detail_screen(db, content, settings, user_id, order_id)
                text, kb = screen if screen else screen_for(user_id)
        else:
            lines = ["🧾 <b>Заказы созданы и разделены по Apple ID</b>", SEP]
            rows = []
            for order_id, payment_id, payment_url in results:
                updated = db.get_order(order_id)
                if not updated:
                    continue
                if not payment_url and updated["status"] == "pending":
                    await activate_order(
                        bot, db, settings, content, order_id, payment_id=payment_id
                    )
                    updated = db.get_order(order_id)
                if updated["status"] == "paid":
                    lines.append(f"✅ Заказ #{order_id} оплачен · {money(updated['total'])}")
                else:
                    lines.append(
                        f"#{order_id} · {money(updated['total'])} · "
                        f"Apple ID: {esc(updated['apple_account'] or '—')}"
                    )
                    if payment_url:
                        rows.append(
                            [
                                btn(
                                    f"💳 Оплатить #{order_id} · {money(updated['total'])}",
                                    url=payment_url,
                                )
                            ]
                        )
            lines += [
                "",
                "Оплатите каждый заказ отдельно — после оплаты ссылки и инструкции придут автоматически.",
            ]
            rows.append([btn("📦 Мои заказы", "orders"), btn("🏠 Главное меню", "menu")])
            text = "\n".join(lines)
            kb = InlineKeyboardMarkup(inline_keyboard=rows)
        await callback.answer()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("order:check:"))
    async def cb_order_check(callback: CallbackQuery) -> None:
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
        if order["status"] == "paid":
            await callback.answer("Заказ уже оплачен")
            screen = order_detail_screen(db, content, settings, user_id, order_id)
            if screen:
                await edit_screen(callback, screen[0], screen[1])
            return
        if order["status"] == "canceled":
            await callback.answer("Платёж отменён. Оформите заказ заново.", show_alert=True)
            screen = order_detail_screen(db, content, settings, user_id, order_id)
            if screen:
                await edit_screen(callback, screen[0], screen[1])
            return
        if (order["payment_provider"] or "") == "telegram_stars":
            await callback.answer(
                "Оплата звёздами подтверждается автоматически после оплаты счёта в Telegram.",
                show_alert=True,
            )
            return
        if not order["payment_id"] or payment_manager is None:
            await callback.answer("Проверка оплаты сейчас недоступна", show_alert=True)
            return
        bot: Bot = callback.bot  # type: ignore[assignment]
        try:
            status = await refresh_order_payment(
                bot, db, settings, content, payment_manager, order_id
            )
        except Exception:
            log.exception("Payment check failed for order #%s", order_id)
            await callback.answer(
                "Не удалось проверить оплату. Попробуйте через минуту.", show_alert=True
            )
            return
        updated = db.get_order(order_id)
        if status == "paid" and updated and updated["status"] == "paid":
            await callback.answer("Оплата получена!")
            screen = order_detail_screen(db, content, settings, user_id, order_id)
            if screen:
                await edit_screen(callback, screen[0], screen[1])
        elif status == "canceled":
            await callback.answer("Платёж отменён. Оформите заказ заново.", show_alert=True)
            screen = order_detail_screen(db, content, settings, user_id, order_id)
            if screen:
                await edit_screen(callback, screen[0], screen[1])
        else:
            await callback.answer(
                "Оплата ещё не поступила. Проверьте через минуту — бот пришлёт ссылки автоматически.",
                show_alert=True,
            )

    return router
