from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import Content, Settings
from db import Database
from handlers.common import (
    CATALOG_PHOTO,
    MAIN_MENU_PHOTO,
    edit_screen,
    send_photo_screen,
    show_photo_screen,
)
from screens import (
    SEP,
    btn,
    catalog_screen,
    category_screen,
    main_inline_kb,
    order_detail_screen,
    orders_screen,
    profile_screen,
    render_template,
)
from services import refresh_order_payment
from utils import esc, is_http_url, truncate

log = logging.getLogger(__name__)


class SupportForm(StatesGroup):
    waiting_message = State()


def build_catalog_router(
    db: Database, settings: Settings, content: Content, payment_manager=None
) -> Router:
    router = Router(name="catalog")

    def start_screen() -> tuple[str, InlineKeyboardMarkup]:
        return render_template(content.start_text, content, settings), main_inline_kb(content)

    def how_screen() -> tuple[str, InlineKeyboardMarkup]:
        text = render_template(content.how_it_works, content, settings)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [btn("🛍 Каталог", "catalog"), btn("🏠 Главное меню", "menu")]
            ]
        )
        return text, kb

    def support_screen() -> tuple[str, InlineKeyboardMarkup]:
        text = render_template(content.support_text, content, settings)
        text += (
            "\n\n✍️ Напишите вопрос следующим сообщением — "
            "мы передадим его в поддержку."
        )
        rows = []
        if is_http_url(content.support_url):
            rows.append([btn("💬 Написать в поддержку", url=content.support_url.strip())])
        rows.append([btn("🏠 Главное меню", "menu")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    def offer_screen() -> tuple[str, InlineKeyboardMarkup]:
        text = render_template(content.offer_text, content, settings)
        rows = []
        if is_http_url(content.offer_url):
            rows.append([btn("📄 Открыть оферту", url=content.offer_url.strip())])
        rows.append([btn("⬅️ Вернуться в корзину", "cart")])
        rows.append([btn("🏠 Главное меню", "menu")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    def paysupport_screen() -> tuple[str, InlineKeyboardMarkup]:
        text = render_template(content.support_text, content, settings)
        text += (
            "\n\n<b>Оплата и возврат</b>\n"
            "Если нужна помощь по оплате заказа или возврат средств за оплату "
            "звёздами Telegram — опишите ситуацию следующим сообщением. "
            "Укажите номер заказа, если он уже есть."
        )
        rows = []
        if is_http_url(content.support_url):
            rows.append([btn("💬 Написать в поддержку", url=content.support_url.strip())])
        rows.append([btn("🏠 Главное меню", "menu")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    def profile_for(user) -> tuple[str, InlineKeyboardMarkup]:
        name = user.full_name or user.first_name or "—"
        return profile_screen(db, content, settings, user.id, name)

    # ---------- commands ----------

    @router.message(CommandStart())
    async def cmd_start(message: Message, command: CommandObject, state: FSMContext) -> None:
        await state.clear()
        args = (command.args or "").strip()
        if args.startswith("order_"):
            try:
                order_id = int(args.split("_", 1)[1])
            except (ValueError, IndexError):
                order_id = 0
            if order_id:
                order = db.get_order(order_id)
                if order and int(order["user_id"]) == message.from_user.id:
                    provider = order["payment_provider"] if "payment_provider" in order.keys() else ""
                    if (
                        order["status"] == "pending"
                        and order["payment_id"]
                        and provider != "telegram_stars"
                        and payment_manager is not None
                    ):
                        try:
                            await refresh_order_payment(
                                message.bot, db, settings, content, payment_manager, order_id
                            )
                        except Exception:
                            log.exception("Payment check failed for order #%s", order_id)
                    screen = order_detail_screen(
                        db, content, settings, message.from_user.id, order_id
                    )
                    if screen:
                        await message.answer(screen[0], reply_markup=screen[1])
                        return
        text, kb = start_screen()
        await send_photo_screen(message, MAIN_MENU_PHOTO, text, kb)

    @router.message(Command("menu", "help"))
    async def cmd_menu(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = start_screen()
        await send_photo_screen(message, MAIN_MENU_PHOTO, text, kb)

    @router.message(Command("catalog"))
    async def cmd_catalog(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = catalog_screen(db, content, settings, message.from_user.id)
        await send_photo_screen(message, CATALOG_PHOTO, text, kb)

    @router.message(Command("profile"))
    async def cmd_profile(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = profile_for(message.from_user)
        await message.answer(text, reply_markup=kb)

    @router.message(Command("orders"))
    async def cmd_orders(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = orders_screen(db, content, settings, message.from_user.id)
        await message.answer(text, reply_markup=kb)

    @router.message(Command("paysupport"))
    async def cmd_paysupport(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = paysupport_screen()
        await state.set_state(SupportForm.waiting_message)
        await message.answer(text, reply_markup=kb)

    @router.message(Command("support", "how", "offer"))
    async def cmd_misc(message: Message, state: FSMContext) -> None:
        await state.clear()
        command = (message.text or "").split(maxsplit=1)[0].lstrip("/").split("@")[0].lower()
        if command == "support":
            text, kb = support_screen()
            await state.set_state(SupportForm.waiting_message)
        elif command == "offer":
            text, kb = offer_screen()
        else:
            text, kb = how_screen()
        await message.answer(text, reply_markup=kb)

    # ---------- callbacks: static screens ----------

    @router.callback_query(F.data == "menu")
    async def cb_menu(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = start_screen()
        await show_photo_screen(callback, MAIN_MENU_PHOTO, text, kb)

    @router.callback_query(F.data == "how")
    async def cb_how(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = how_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "support")
    async def cb_support(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        text, kb = support_screen()
        await state.set_state(SupportForm.waiting_message)
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "offer")
    async def cb_offer(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = offer_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "noop")
    async def cb_noop(callback: CallbackQuery) -> None:
        await callback.answer()

    # ---------- callbacks: catalog ----------

    @router.callback_query(F.data == "catalog")
    async def cb_catalog(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = catalog_screen(db, content, settings, callback.from_user.id)
        await show_photo_screen(callback, CATALOG_PHOTO, text, kb)

    @router.callback_query(F.data.startswith("cat:"))
    async def cb_category(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        try:
            _, cat_s, page_s = callback.data.split(":")
            category_id, page = int(cat_s), int(page_s)
        except ValueError:
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        screen = category_screen(db, content, settings, callback.from_user.id, category_id, page)
        if not screen:
            await callback.answer("Раздел не найден", show_alert=True)
            text, kb = catalog_screen(db, content, settings, callback.from_user.id)
            await show_photo_screen(callback, CATALOG_PHOTO, text, kb)
            return
        await callback.answer()
        await edit_screen(callback, screen[0], screen[1])

    @router.callback_query(F.data.startswith("toggle:"))
    async def cb_toggle(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        try:
            _, pid_s, cat_s, page_s = callback.data.split(":")
            product_id, category_id, page = int(pid_s), int(cat_s), int(page_s)
        except ValueError:
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        try:
            added = db.toggle_cart(callback.from_user.id, product_id)
        except ValueError:
            await callback.answer("Приложение сейчас недоступно", show_alert=True)
            return
        is_catalog = category_id == 0
        if is_catalog:
            text, kb = catalog_screen(db, content, settings, callback.from_user.id)
        else:
            screen = category_screen(
                db, content, settings, callback.from_user.id, category_id, page
            )
            if screen:
                text, kb = screen
            else:
                is_catalog = True
                text, kb = catalog_screen(db, content, settings, callback.from_user.id)
        await callback.answer("Добавлено в корзину" if added else "Удалено из корзины")
        if is_catalog:
            await show_photo_screen(callback, CATALOG_PHOTO, text, kb)
        else:
            await edit_screen(callback, text, kb)

    @router.message(SupportForm.waiting_message)
    async def msg_support_request(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if not text:
            await message.answer("Пожалуйста, опишите вопрос текстом одним сообщением.")
            return
        if text.startswith("/"):
            await state.clear()
            await message.answer(
                "Опишите вопрос текстом или откройте меню.",
                reply_markup=main_inline_kb(content),
            )
            return
        if not settings.admin_ids:
            await message.answer("Поддержка временно недоступна. Попробуйте позже.")
            return
        user = message.from_user
        if user is None:
            return
        username = f"@{user.username}" if user.username else "—"
        full_name = user.full_name or user.first_name or "—"
        safe_text = esc(truncate(text, 3200))
        admin_text = (
            "🆘 <b>Обращение в поддержку</b>\n"
            f"От: {esc(full_name)} ({esc(username)})\n"
            f"ID: <code>{int(user.id)}</code>\n"
            f"{SEP}\n{safe_text}\n\n"
            "↩️ Ответьте на это сообщение, чтобы ответить пользователю."
        )
        delivered = 0
        for admin_id in settings.admin_ids:
            try:
                sent = await message.bot.send_message(
                    chat_id=int(admin_id), text=admin_text
                )
            except Exception:
                log.exception("Failed to notify admin %s about support request", admin_id)
                continue
            db.save_support_message(
                user_id=int(user.id),
                user_message_id=int(message.message_id),
                admin_id=int(admin_id),
                admin_chat_id=int(sent.chat.id),
                admin_message_id=int(sent.message_id),
            )
            delivered += 1
        if delivered == 0:
            await message.answer(
                "Не удалось передать сообщение в поддержку. Попробуйте ещё раз позже."
            )
            return
        await state.clear()
        await message.answer(
            "✅ Сообщение отправлено в поддержку. Ответ придёт сюда — "
            "можно продолжать пользоваться ботом.",
            reply_markup=main_inline_kb(content),
        )

    # ---------- fallbacks ----------

    @router.callback_query()
    async def cb_unknown(callback: CallbackQuery) -> None:
        await callback.answer("Кнопка устарела. Откройте меню заново.", show_alert=True)

    @router.message(StateFilter(None))
    async def msg_unknown(message: Message, state: FSMContext) -> None:
        await state.clear()
        text, kb = start_screen()
        await message.answer(
            "Я не понял сообщение. Откройте нужный раздел кнопками ниже.",
            reply_markup=kb,
        )

    return router
