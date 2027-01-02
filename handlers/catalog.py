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
from utils import esc, format_dt, is_http_url, truncate

log = logging.getLogger(__name__)


class SupportForm(StatesGroup):
    waiting_message = State()
    waiting_reply = State()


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
            "\n\n🎫 <b>Тикет-система</b>\n"
            "Создайте обращение — ему присвоится номер, а ответ придёт в этот чат. "
            "История переписки сохраняется в разделе «Мои обращения»."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [btn("✍️ Создать обращение", "ticket:new")],
                [btn("📂 Мои обращения", "ticket:list"), btn("🏠 Главное меню", "menu")],
            ]
        )
        return text, kb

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
            "Укажите номер заказа, если он уже есть. Мы создадим обращение в поддержку."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [btn("📂 Мои обращения", "ticket:list"), btn("🏠 Главное меню", "menu")]
            ]
        )
        return text, kb

    def ticket_status_label(status: str) -> str:
        return {
            "open": "🟢 Открыто",
            "answered": "💬 Есть ответ",
            "closed": "✅ Закрыто",
        }.get(str(status or "").strip(), str(status or "—"))

    def ticket_list_screen(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
        tickets = db.get_user_support_tickets(int(user_id), limit=10)
        if not tickets:
            text = (
                "<b>Мои обращения</b>\n"
                f"{SEP}\n"
                "У вас пока нет обращений. Создайте новое — ответ придёт в этот чат."
            )
            rows = [
                [btn("✍️ Создать обращение", "ticket:new")],
                [btn("🏠 Главное меню", "menu")],
            ]
            return text, InlineKeyboardMarkup(inline_keyboard=rows)

        lines = [f"<b>Мои обращения</b>\n{SEP}"]
        rows: list[list] = []
        for ticket in tickets:
            ticket_id = int(ticket["id"])
            status = ticket_status_label(ticket["status"])
            subject = str(ticket["subject"] or "").strip() or "Без темы"
            lines.append(
                f"🎫 <b>Обращение #{ticket_id}</b> · {status}\n"
                f"{esc(truncate(subject, 60))}\n"
                f"Обновлено: {format_dt(ticket['updated_at'])}"
            )
            rows.append([btn(f"🎫 Обращение #{ticket_id} · {status}", f"ticket:view:{ticket_id}")])
        lines.append(f"{SEP}\nНажмите на обращение, чтобы открыть переписку.")
        rows.append([btn("✍️ Создать обращение", "ticket:new")])
        rows.append([btn("🏠 Главное меню", "menu")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def ticket_view_screen(
        ticket, messages, notice: str = ""
    ) -> tuple[str, InlineKeyboardMarkup]:
        ticket_id = int(ticket["id"])
        status = ticket_status_label(ticket["status"])
        lines = [f"🎫 <b>Обращение #{ticket_id}</b> · {status}"]
        subject = str(ticket["subject"] or "").strip()
        if subject:
            lines.append(f"Тема: {esc(truncate(subject, 80))}")
        lines.append(SEP)
        if notice:
            lines.append(f"{notice}\n")
        if not messages:
            lines.append("Сообщений пока нет.")
        else:
            for item in messages:
                who = "Вы" if str(item["direction"]) == "user" else "Поддержка"
                body = esc(truncate(str(item["text"] or ""), 600))
                lines.append(
                    f"<b>{who}</b> · {format_dt(item['created_at'])}\n{body}"
                )
        lines.append(SEP)
        rows: list[list] = []
        if str(ticket["status"]) != "closed":
            rows.append([btn("✍️ Написать в обращение", f"ticket:reply:{ticket_id}")])
            rows.append([btn("✅ Закрыть обращение", f"ticket:close:{ticket_id}", style="danger")])
        rows.append([btn("⬅️ Мои обращения", "ticket:list")])
        rows.append([btn("🏠 Главное меню", "menu")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    async def notify_admins_ticket(
        bot, ticket_id: int, user, text: str, kind: str = "support", is_new: bool = True
    ) -> int:
        if not settings.admin_ids:
            return 0
        username = f"@{user.username}" if getattr(user, "username", None) else "—"
        full_name = user.full_name or user.first_name or "—"
        safe_text = esc(truncate(text, 3200))
        if is_new:
            lines = [
                f"🎫 <b>Новое обращение #{ticket_id}</b>",
                f"От: {esc(full_name)} ({esc(username)})",
                f"ID: <code>{int(user.id)}</code>",
                f"Тип: {'Оплата и возврат' if kind == 'payment' else 'Общий вопрос'}",
                SEP,
                safe_text,
                "",
                "↩️ Ответьте на это сообщение, чтобы ответить пользователю в обращении.",
            ]
        else:
            lines = [
                f"💬 <b>Новое сообщение в обращении #{ticket_id}</b>",
                f"От: {esc(full_name)} ({esc(username)})",
                f"ID: <code>{int(user.id)}</code>",
                SEP,
                safe_text,
                "",
                "↩️ Ответьте на это сообщение, чтобы ответить пользователю в обращении.",
            ]
        admin_text = "\n".join(lines)
        delivered = 0
        for admin_id in settings.admin_ids:
            try:
                sent = await bot.send_message(chat_id=int(admin_id), text=admin_text)
            except Exception:
                log.exception(
                    "Failed to notify admin %s about support ticket #%s",
                    admin_id,
                    ticket_id,
                )
                continue
            db.save_support_ticket_admin_notification(
                ticket_id, int(admin_id), int(sent.chat.id), int(sent.message_id)
            )
            delivered += 1
        return delivered

    def parse_ticket_id(data: str) -> int | None:
        parts = (data or "").split(":")
        if len(parts) < 3:
            return None
        try:
            return int(parts[2])
        except ValueError:
            return None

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
        await state.update_data(ticket_kind="payment")
        await message.answer(text, reply_markup=kb)

    @router.message(Command("support", "how", "offer"))
    async def cmd_misc(message: Message, state: FSMContext) -> None:
        await state.clear()
        command = (message.text or "").split(maxsplit=1)[0].lstrip("/").split("@")[0].lower()
        if command == "support":
            text, kb = support_screen()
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
        await state.clear()
        await callback.answer()
        text, kb = support_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("ticket:new"))
    async def cb_ticket_new(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        kind = "payment" if str(callback.data).endswith(":payment") else "support"
        await state.set_state(SupportForm.waiting_message)
        await state.update_data(ticket_kind=kind)
        if kind == "payment":
            text = (
                "✍️ <b>Обращение по оплате</b>\n"
                f"{SEP}\n"
                "Опишите вопрос по оплате или возврату одним сообщением. "
                "Мы создадим обращение и передадим его в поддержку — ответ придёт в этот чат."
            )
        else:
            text = (
                "✍️ <b>Новое обращение</b>\n"
                f"{SEP}\n"
                "Опишите вопрос одним сообщением. Мы создадим обращение и передадим его "
                "в поддержку — ответ придёт в этот чат."
            )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[btn("✖️ Отмена", "ticket:cancel", style="danger")]]
        )
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "ticket:cancel")
    async def cb_ticket_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer("Отменено")
        text, kb = support_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "ticket:list")
    async def cb_ticket_list(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = ticket_list_screen(callback.from_user.id)
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("ticket:view:"))
    async def cb_ticket_view(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        ticket_id = parse_ticket_id(str(callback.data))
        ticket = (
            db.get_support_ticket_for_user(ticket_id, callback.from_user.id)
            if ticket_id is not None
            else None
        )
        if not ticket:
            await callback.answer("Обращение не найдено", show_alert=True)
            return
        await callback.answer()
        messages = db.get_support_ticket_messages(int(ticket["id"]), limit=5)
        text, kb = ticket_view_screen(ticket, messages)
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("ticket:reply:"))
    async def cb_ticket_reply(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        ticket_id = parse_ticket_id(str(callback.data))
        ticket = (
            db.get_support_ticket_for_user(ticket_id, callback.from_user.id)
            if ticket_id is not None
            else None
        )
        if not ticket:
            await callback.answer("Обращение не найдено", show_alert=True)
            return
        if str(ticket["status"]) == "closed":
            await callback.answer("Обращение закрыто. Создайте новое.", show_alert=True)
            return
        await callback.answer()
        await state.set_state(SupportForm.waiting_reply)
        await state.update_data(ticket_id=int(ticket["id"]))
        text = (
            f"✍️ <b>Обращение #{int(ticket['id'])}</b>\n"
            f"{SEP}\n"
            "Напишите сообщение следующим отправлением — оно добавится в переписку "
            "и придёт в поддержку."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [btn("⬅️ К обращению", f"ticket:view:{int(ticket['id'])}")],
                [btn("✖️ Отмена", "ticket:cancel", style="danger")],
            ]
        )
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("ticket:close:"))
    async def cb_ticket_close(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        ticket_id = parse_ticket_id(str(callback.data))
        ticket = (
            db.get_support_ticket_for_user(ticket_id, callback.from_user.id)
            if ticket_id is not None
            else None
        )
        if not ticket:
            await callback.answer("Обращение не найдено", show_alert=True)
            return
        if str(ticket["status"]) == "closed":
            await callback.answer("Обращение уже закрыто")
        else:
            db.close_support_ticket(int(ticket["id"]), callback.from_user.id)
            await callback.answer("Обращение закрыто")
        ticket = db.get_support_ticket(int(ticket["id"])) or ticket
        messages = db.get_support_ticket_messages(int(ticket["id"]), limit=5)
        text, kb = ticket_view_screen(ticket, messages)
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
        data = await state.get_data()
        kind = str(data.get("ticket_kind") or "support")
        ticket_id = db.create_support_ticket(
            int(user.id), text, subject=truncate(text, 80)
        )
        delivered = await notify_admins_ticket(
            message.bot, ticket_id, user, text, kind=kind, is_new=True
        )
        await state.clear()
        if delivered == 0:
            await message.answer(
                f"⚠️ Обращение <b>#{ticket_id}</b> сохранено, но не удалось "
                "уведомить поддержку. Попробуйте написать ещё раз позже."
            )
            return
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [btn("📂 Мои обращения", "ticket:list")],
                [btn("🏠 Главное меню", "menu")],
            ]
        )
        await message.answer(
            f"✅ Обращение <b>#{ticket_id}</b> создано. Ответ придёт в этот чат — "
            "история переписки сохранится в «Мои обращения».",
            reply_markup=kb,
        )

    @router.message(SupportForm.waiting_reply)
    async def msg_support_reply(message: Message, state: FSMContext) -> None:
        user = message.from_user
        data = await state.get_data()
        try:
            ticket_id = int(data.get("ticket_id") or 0)
        except (TypeError, ValueError):
            ticket_id = 0
        ticket = (
            db.get_support_ticket_for_user(ticket_id, int(user.id))
            if user is not None and ticket_id
            else None
        )
        if not ticket:
            await state.clear()
            await message.answer(
                "Обращение не найдено. Откройте «Мои обращения» в разделе поддержки."
            )
            return
        text = (message.text or "").strip()
        if not text:
            await message.answer("Пожалуйста, напишите сообщение текстом.")
            return
        if text.startswith("/"):
            await state.clear()
            await message.answer("Напишите сообщение текстом или откройте меню.")
            return
        if str(ticket["status"]) == "closed":
            await state.clear()
            await message.answer(
                "Обращение закрыто. Создайте новое обращение в разделе поддержки."
            )
            return
        db.add_support_ticket_message(int(ticket["id"]), int(user.id), "user", text)
        delivered = await notify_admins_ticket(
            message.bot, int(ticket["id"]), user, text, is_new=False
        )
        await state.clear()
        ticket = db.get_support_ticket(int(ticket["id"])) or ticket
        view_text, kb = ticket_view_screen(
            ticket, db.get_support_ticket_messages(int(ticket["id"]), limit=5)
        )
        prefix = "✅ Сообщение добавлено в обращение."
        if delivered == 0:
            prefix += " Не удалось уведомить поддержку — попробуйте позже."
        await message.answer(prefix + "\n\n" + view_text, reply_markup=kb)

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
