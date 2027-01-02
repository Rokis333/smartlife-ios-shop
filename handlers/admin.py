from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone

from aiogram import F, Router
from aiogram.filters import BaseFilter, Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)

from code_flow import (
    fulfillment_error_text,
    fulfillment_success_text,
    normalize_verification_code,
    refresh_admin_code_messages,
)
from config import Content, Settings
from db import Database
from handlers.common import edit_screen
from screens import (
    SEP,
    btn,
    order_status_label,
    render_template,
)
from services import activate_order, send_order_links
from utils import esc, format_dt, is_http_url, money, to_iso, utcnow

log = logging.getLogger(__name__)

DEFAULT_INSTRUCTION = (
    "1. Откройте ссылку на установку в Safari на iPhone (не во встроенном браузере Telegram).\n"
    "2. Нажмите «Установить» и подтвердите установку.\n"
    "3. Если появится предупреждение о разработчике: Настройки → Основные → VPN и управление устройством → выберите профиль → «Доверять».\n"
    "4. Если приложение попросит код подтверждения, нажмите «Я отправил(а) код».\n"
    "5. После установки вернитесь в свой аккаунт App Store, если выходили из него."
)


class IsAdmin(BaseFilter):
    def __init__(self, admin_ids: tuple[int, ...]) -> None:
        self.admin_ids = set(admin_ids)

    async def __call__(self, event: TelegramObject) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user is not None and user.id in self.admin_ids)


class ReplyToCodeRequest(BaseFilter):
    """Срабатывает, если админ ответил (reply) на сообщение бота о заявке на код."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(self, message: Message) -> bool | dict:
        reply = getattr(message, "reply_to_message", None)
        chat = getattr(message, "chat", None)
        if not reply or not chat:
            return False
        request = self.db.find_code_request_by_message(int(chat.id), int(reply.message_id))
        if not request:
            return False
        return {"code_request": request}


class ReplyToSupport(BaseFilter):
    """Срабатывает, если админ ответил (reply) на уведомление о тикете поддержки."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(self, message: Message) -> bool | dict:
        reply = getattr(message, "reply_to_message", None)
        chat = getattr(message, "chat", None)
        if not reply or not chat:
            return False
        ticket = self.db.find_support_ticket_by_admin_message(
            int(chat.id), int(reply.message_id)
        )
        if ticket:
            return {"support_ticket": ticket, "support_ticket_is_new": True}
        legacy = self.db.find_support_request(int(chat.id), int(reply.message_id))
        if not legacy:
            return False
        return {"support_ticket": legacy, "support_ticket_is_new": False}


class AddProduct(StatesGroup):
    category = State()
    name = State()
    price = State()
    version = State()
    ios = State()
    note = State()
    url = State()
    instruction = State()
    hit = State()


class AdminForm(StatesGroup):
    waiting_price = State()
    waiting_global = State()
    waiting_bulk = State()
    promo_code = State()
    promo_percent = State()
    promo_type = State()
    promo_limit_uses = State()
    promo_limit_until = State()


def build_admin_router(
    db: Database, settings: Settings, content: Content, catalog_path
) -> Router:
    router = Router(name="admin")
    admin_filter = IsAdmin(settings.admin_ids)
    router.message.filter(admin_filter)
    router.callback_query.filter(admin_filter)

    def cancel_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✖️ Отмена",
                        callback_data="adm:add:cancel",
                        style="danger",
                    )
                ]
            ]
        )

    async def apply_code_to_request(message: Message, request_id: int, raw_code: str) -> None:
        code = normalize_verification_code(raw_code)
        if not code:
            await message.answer(
                "Код должен состоять из 6 цифр. Попробуйте ещё раз или введите "
                f"<code>/code {int(request_id)} 123456</code>."
            )
            return
        status, request = db.fulfill_code_request(request_id, code, int(message.from_user.id))
        if status not in ("ok", "updated") or request is None:
            await message.answer(fulfillment_error_text(status, request_id))
            return
        await message.answer(
            fulfillment_success_text(request, updated=(status == "updated"))
        )
        await refresh_admin_code_messages(message.bot, db, settings, request_id)

    def admin_menu_text() -> str:
        stats = db.get_stats()
        return "\n".join(
            [
                "🛠 <b>Админ-панель</b>",
                SEP,
                f"Пользователей: {stats['users']}",
                f"Товаров в каталоге: {stats['products']}",
                f"Заказов всего: {stats['orders_total']}",
                f"Оплаченных: {stats['paid_orders']} на {money(stats['revenue'])}",
                f"Ожидают оплаты: {stats['pending_orders']}",
                "",
                "<b>Команды</b>",
                "/addproduct — добавить товар пошагово",
                "/products — список товаров",
                "/reload — перечитать data/catalog.json",
                "/promo КОД ПРОЦЕНТ [ЛИМИТ] — создать промокод",
                "/setlink ID URL — заменить ссылку на установку",
                "/setprice ID ЦЕНА — изменить цену",
                "/code ID_ЗАЯВКИ КОД — выдать код подтверждения (или ответьте на уведомление кодом)",
                "/hide ID · /show ID · /sethit ID 1|0",
                "/cancel — отменить действие",
            ]
        )

    def admin_menu_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [btn("📦 Заказы", "adm:orders:0"), btn("🛍 Товары и цены", "adm:products")],
                [btn("💸 Скидки", "adm:discounts"), btn("🎟 Промокоды", "adm:promos")],
                [btn("🔄 Обновить каталог из JSON", "adm:reload")],
            ]
        )

    def product_added_text(product) -> str:
        category = db.get_category(int(product["category_id"]))
        lines = [
            "✅ <b>Товар добавлен</b>",
            SEP,
            f"ID: <code>{int(product['id'])}</code>",
            f"Название: {esc(product['name'])}",
            f"Цена: {money(product['price_rub'])}",
            f"Раздел: {esc(category['title'] if category else '—')}",
        ]
        if product["version"]:
            lines.append(f"Версия: {esc(product['version'])}")
        if product["ios_min"]:
            lines.append(f"Требования: {esc(product['ios_min'])}")
        lines.append(f"Ссылка: {esc(product['install_url'])}")
        lines.append(f"В подборке «Хиты»: {'да' if product['is_hit'] else 'нет'}")
        return "\n".join(lines)

    def product_listing() -> str:
        products = db.list_products(active_only=False, limit=100)
        if not products:
            return "Товаров пока нет. Добавьте через /addproduct или data/catalog.json."
        categories = {int(c["id"]): c for c in db.get_categories_with_counts()}
        lines = ["🛍 <b>Товары</b> (первые 25)", SEP]
        for product in products[:25]:
            category = categories.get(int(product["category_id"]))
            cat_title = category["title"] if category else "—"
            flags = []
            flags.append("вкл" if product["is_active"] else "скрыт")
            if product["is_hit"]:
                flags.append("⭐")
            lines.append(
                f"#{int(product['id'])} · {esc(product['name'])} · {money(product['price_rub'])} · "
                f"{esc(cat_title)} · {', '.join(flags)}"
            )
        lines += [
            "",
            "Изменить: /setlink ID URL, /setprice ID ЦЕНА, /hide ID, /show ID, /sethit ID 1|0",
            "Все товары и поля — в data/catalog.json (затем /reload).",
        ]
        return "\n".join(lines)

    # ---------- admin commands ----------

    @router.message(Command("admin"))
    async def cmd_admin(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer(admin_menu_text(), reply_markup=admin_menu_kb())

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        await state.clear()
        await message.answer("Действие отменено." if current else "Сейчас нечего отменять.")

    @router.message(Command("reload"))
    async def cmd_reload(message: Message, state: FSMContext) -> None:
        await state.clear()
        try:
            payload = json.loads(catalog_path.read_text(encoding="utf-8"))
            cats, prods = db.import_catalog(payload)
        except FileNotFoundError:
            await message.answer(f"Файл каталога не найден: <code>{esc(catalog_path)}</code>")
            return
        except Exception as exc:
            log.exception("Catalog reload failed")
            await message.answer(f"Не удалось загрузить каталог: {esc(exc)}")
            return
        await message.answer(f"✅ Каталог обновлён: разделов {cats}, товаров {prods}.")

    @router.message(Command("products"))
    async def cmd_products(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer(product_listing())

    @router.message(Command("setlink"))
    async def cmd_setlink(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) < 3 or not parts[1].isdigit() or not is_http_url(parts[2].strip()):
            await message.answer("Использование: <code>/setlink ID https://…</code>")
            return
        product_id = int(parts[1])
        url = parts[2].strip()
        if len(url) > 500:
            await message.answer("Ссылка слишком длинная (максимум 500 символов).")
            return
        if not db.update_product(product_id, install_url=url):
            await message.answer("Товар с таким ID не найден.")
            return
        await message.answer(f"✅ Ссылка для товара #{product_id} обновлена.")

    @router.message(Command("setprice"))
    async def cmd_setprice(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split()
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].replace("₽", "").isdigit():
            await message.answer("Использование: <code>/setprice ID ЦЕНА</code> (целое число рублей, можно 0)")
            return
        product_id = int(parts[1])
        price = int(parts[2].replace("₽", ""))
        if price > 1_000_000:
            await message.answer("Слишком большая цена.")
            return
        if not db.update_product(product_id, price_rub=price):
            await message.answer("Товар с таким ID не найден.")
            return
        await message.answer(f"✅ Цена товара #{product_id}: {money(price)}.")

    @router.message(Command("hide", "show"))
    async def cmd_visibility(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            await message.answer("Использование: <code>/hide ID</code> или <code>/show ID</code>")
            return
        visible = parts[0].lstrip("/").split("@")[0].lower() == "show"
        product_id = int(parts[1])
        if not db.update_product(product_id, is_active=visible):
            await message.answer("Товар с таким ID не найден.")
            return
        await message.answer(
            f"✅ Товар #{product_id} теперь {'показан в каталоге' if visible else 'скрыт из каталога'}."
        )

    @router.message(Command("sethit"))
    async def cmd_sethit(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split()
        if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in ("0", "1"):
            await message.answer("Использование: <code>/sethit ID 1</code> (в хиты) или <code>/sethit ID 0</code>")
            return
        product_id = int(parts[1])
        hit = parts[2] == "1"
        if not db.update_product(product_id, is_hit=hit):
            await message.answer("Товар с таким ID не найден.")
            return
        await message.answer(f"✅ Товар #{product_id}: признак «Хит» — {'да' if hit else 'нет'}.")

    @router.message(Command("code"))
    async def cmd_code(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split()
        if len(parts) != 3 or not parts[1].isdigit():
            await message.answer(
                "Использование: <code>/code ID_ЗАЯВКИ 123456</code>\n"
                "ID заявки указан в уведомлении о запросе кода. "
                "Также можно просто ответить на это уведомление кодом из 6 цифр."
            )
            return
        await apply_code_to_request(message, int(parts[1]), parts[2])

    @router.message(ReplyToCodeRequest(db), F.text, ~F.text.startswith("/"))
    async def msg_reply_code(message: Message, state: FSMContext, code_request) -> None:
        await state.clear()
        await apply_code_to_request(message, int(code_request["id"]), message.text or "")

    @router.message(ReplyToSupport(db), F.text, ~F.text.startswith("/"))
    async def msg_reply_support(
        message: Message,
        state: FSMContext,
        support_ticket,
        support_ticket_is_new: bool = False,
    ) -> None:
        await state.clear()
        user_id = int(support_ticket["user_id"])
        text = (message.text or "").strip()
        if not text:
            await message.answer("Отправьте ответ пользователю текстом.")
            return
        if support_ticket_is_new:
            ticket_id = int(support_ticket["id"])
            if not db.add_support_ticket_message(
                ticket_id, int(message.from_user.id), "admin", text
            ):
                await message.answer("Обращение не найдено.")
                return
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [btn("📂 Открыть обращение", f"ticket:view:{ticket_id}")],
                    [btn("✍️ Написать в обращение", f"ticket:reply:{ticket_id}")],
                ]
            )
            try:
                await message.bot.send_message(
                    chat_id=user_id,
                    text=f"💬 <b>Ответ поддержки · обращение #{ticket_id}</b>\n{esc(text)}",
                    reply_markup=kb,
                )
            except Exception:
                log.exception("Failed to send support ticket #%s reply to user %s", ticket_id, user_id)
                await message.answer(
                    "Не удалось отправить ответ пользователю — возможно, он заблокировал бота."
                )
                return
            await message.answer(
                f"✅ Ответ отправлен пользователю (обращение #{ticket_id})."
            )
            return
        try:
            await message.bot.send_message(
                chat_id=user_id,
                text=f"💬 <b>Ответ поддержки</b>\n{esc(text)}",
            )
        except Exception:
            log.exception("Failed to send support reply to user %s", user_id)
            await message.answer(
                "Не удалось отправить ответ пользователю — возможно, он заблокировал бота."
            )
            return
        await message.answer("✅ Ответ отправлен пользователю.")

    @router.message(Command("promo"))
    async def cmd_promo(message: Message, state: FSMContext) -> None:
        await state.clear()
        parts = (message.text or "").split()
        if len(parts) < 3 or len(parts) > 4 or not parts[2].isdigit():
            await message.answer(
                "Использование: <code>/promo КОД ПРОЦЕНТ [ЛИМИТ]</code>\n"
                "Например: <code>/promo НОВЫЙГОД 15 100</code>"
            )
            return
        code, percent_s = parts[1], parts[2]
        max_uses = None
        if len(parts) == 4:
            if not parts[3].isdigit():
                await message.answer("Лимит использований должен быть числом.")
                return
            max_uses = int(parts[3])
        try:
            code = db.upsert_promo(code, int(percent_s), max_uses)
        except ValueError as exc:
            await message.answer(f"Ошибка: {esc(exc)}")
            return
        limit_text = f", лимит {max_uses}" if max_uses is not None else ", без лимита"
        await message.answer(f"✅ Промокод «{esc(code)}»: скидка {int(percent_s)}%{limit_text}.")

    # ---------- add product wizard ----------

    @router.message(Command("addproduct"))
    async def cmd_addproduct(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(AddProduct.category)
        await state.set_data({})
        await message.answer(
            "➕ <b>Новый товар</b>\n\n"
            "Шаг 1 из 8. Введите название раздела, например «Банковские приложения». "
            "Если такого раздела ещё нет — создам новый.\n\n/cancel — отменить.",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.category, F.text, ~F.text.startswith("/"))
    async def step_category(message: Message, state: FSMContext) -> None:
        title = " ".join((message.text or "").split()).strip()
        if not title or len(title) > 80:
            await message.answer("Название раздела должно быть от 1 до 80 символов. Попробуйте ещё раз:")
            return
        try:
            category_id = db.get_or_create_category(title)
        except ValueError as exc:
            await message.answer(f"Ошибка: {esc(exc)}. Попробуйте ещё раз:")
            return
        await state.update_data(category_id=category_id, category_title=title)
        await state.set_state(AddProduct.name)
        await message.answer(
            "Шаг 2 из 8. Введите название приложения, например «ВТБ Онлайн»:",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.name, F.text, ~F.text.startswith("/"))
    async def step_name(message: Message, state: FSMContext) -> None:
        name = " ".join((message.text or "").split()).strip()
        if len(name) < 2 or len(name) > 100:
            await message.answer("Название должно быть от 2 до 100 символов. Попробуйте ещё раз:")
            return
        await state.update_data(name=name)
        await state.set_state(AddProduct.price)
        await message.answer(
            "Шаг 3 из 8. Введите цену в рублях — целое число (можно 0):",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.price, F.text, ~F.text.startswith("/"))
    async def step_price(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").replace("\u00a0", " ").replace(" ", "")
        raw = raw.replace("₽", "").replace("руб.", "").replace("руб", "")
        if not raw.isdigit():
            await message.answer("Цена должна быть целым числом рублей. Например: 249. Попробуйте ещё раз:")
            return
        price = int(raw)
        if price > 1_000_000:
            await message.answer("Слишком большая цена. Максимум 1 000 000 ₽. Попробуйте ещё раз:")
            return
        await state.update_data(price_rub=price)
        await state.set_state(AddProduct.version)
        await message.answer(
            "Шаг 4 из 8. Версия приложения, например 2.0.1. Отправьте «-», чтобы пропустить:",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.version, F.text, ~F.text.startswith("/"))
    async def step_version(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        await state.update_data(version="" if text == "-" else text[:40])
        await state.set_state(AddProduct.ios)
        await message.answer(
            "Шаг 5 из 8. Требования к iOS, например «iOS 16.0+». Отправьте «-», чтобы пропустить:",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.ios, F.text, ~F.text.startswith("/"))
    async def step_ios(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        await state.update_data(ios_min="" if text == "-" else text[:40])
        await state.set_state(AddProduct.note)
        await message.answer(
            "Шаг 6 из 8. Примечание, которое увидит покупатель (например, «На телефоне: «Банк»»). "
            "Отправьте «-», чтобы пропустить:",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.note, F.text, ~F.text.startswith("/"))
    async def step_note(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        await state.update_data(note="" if text == "-" else text[:120])
        await state.set_state(AddProduct.url)
        await message.answer(
            "Шаг 7 из 8. Ссылка на установку, начинается с https://…\n"
            "Именно она придёт покупателю после оплаты:",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.url, F.text, ~F.text.startswith("/"))
    async def step_url(message: Message, state: FSMContext) -> None:
        url = (message.text or "").strip()
        if not is_http_url(url):
            await message.answer("Нужна ссылка вида https://… Попробуйте ещё раз:")
            return
        if len(url) > 500:
            await message.answer("Ссылка слишком длинная (максимум 500 символов).")
            return
        await state.update_data(install_url=url)
        await state.set_state(AddProduct.instruction)
        await message.answer(
            "Шаг 8 из 8. Отправьте инструкцию по установке одним сообщением "
            "(можно с переносами строк). Отправьте «-», чтобы подставить стандартную инструкцию:",
            reply_markup=cancel_kb(),
        )

    @router.message(AddProduct.instruction, F.text, ~F.text.startswith("/"))
    async def step_instruction(message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if text == "-":
            instruction = DEFAULT_INSTRUCTION
        elif not text:
            await message.answer("Инструкция пустая. Отправьте текст или «-» для стандартной.")
            return
        elif len(text) > 3800:
            await message.answer("Слишком длинная инструкция (максимум 3800 символов). Сократите, пожалуйста.")
            return
        else:
            instruction = text
        await state.update_data(instruction=instruction)
        await state.set_state(AddProduct.hit)
        await message.answer(
            "Добавить приложение в подборку «Хиты»?",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="⭐ В «Хиты»",
                            callback_data="adm:add:hit:1",
                            style="success",
                        ),
                        InlineKeyboardButton(
                            text="Обычный товар",
                            callback_data="adm:add:hit:0",
                            style="primary",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            text="✖️ Отмена",
                            callback_data="adm:add:cancel",
                            style="danger",
                        )
                    ],
                ]
            ),
        )

    @router.callback_query(StateFilter(AddProduct.hit), F.data.startswith("adm:add:hit:"))
    async def step_hit(callback: CallbackQuery, state: FSMContext) -> None:
        data = await state.get_data()
        required = ("category_id", "name", "price_rub", "install_url", "instruction")
        if any(key not in data for key in required):
            await state.clear()
            await callback.answer("Сессия устарела. Начните заново: /addproduct", show_alert=True)
            return
        is_hit = callback.data.endswith(":1")
        try:
            product_id = db.create_product(
                category_id=int(data["category_id"]),
                name=str(data["name"]),
                price_rub=int(data["price_rub"]),
                install_url=str(data["install_url"]),
                instruction=str(data["instruction"]),
                version=str(data.get("version") or ""),
                ios_min=str(data.get("ios_min") or ""),
                note=str(data.get("note") or ""),
                is_hit=is_hit,
            )
        except Exception:
            log.exception("Could not create product via wizard")
            await callback.answer("Не удалось сохранить товар. Попробуйте ещё раз.", show_alert=True)
            return
        await state.clear()
        product = db.get_product(product_id)
        await callback.answer("Товар добавлен")
        await edit_screen(
            callback,
            product_added_text(product),
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [btn("➕ Добавить ещё", "adm:add:new"), btn("📋 Товары", "adm:products")],
                    [btn("🏠 Админ-меню", "adm:menu")],
                ]
            ),
        )

    @router.callback_query(F.data == "adm:add:cancel")
    async def cb_add_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer("Отменено")
        await edit_screen(
            callback,
            "Добавление товара отменено.",
            InlineKeyboardMarkup(inline_keyboard=[[btn("🏠 Админ-меню", "adm:menu")]]),
        )

    @router.callback_query(F.data == "adm:add:new")
    async def cb_add_new(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(AddProduct.category)
        await state.set_data({})
        await callback.answer()
        await callback.message.answer(
            "➕ <b>Новый товар</b>\n\n"
            "Шаг 1 из 8. Введите название раздела, например «Банковские приложения».\n\n/cancel — отменить.",
            reply_markup=cancel_kb(),
        )

    # ---------- admin callbacks: menu, orders, products ----------

    def order_admin_screen(order_id: int):
        order = db.get_order(order_id)
        if not order:
            return None
        user = db.get_user(int(order["user_id"]))
        items = db.get_order_items(order_id)
        username = (user["username"] if user else "") or ""
        first_name = (user["first_name"] if user else "") or "—"
        user_line = f"@{esc(username)}" if username else esc(first_name)
        user_line += f" · id <code>{int(order['user_id'])}</code>"
        lines = [
            f"🧾 <b>Заказ #{order_id}</b>",
            SEP,
            f"Статус: {order_status_label(order['status'])}",
            f"Пользователь: {user_line}",
            f"Создан: {format_dt(order['created_at'])}",
        ]
        if order["apple_account"]:
            lines.append(f"Apple ID: <code>{esc(order['apple_account'])}</code>")
        if order["paid_at"]:
            lines.append(f"Оплачен: {format_dt(order['paid_at'])}")
        if order["support_until"]:
            lines.append(f"Поддержка до: {format_dt(order['support_until'])}")
        lines += ["", "<b>Состав</b>"]
        for item in items:
            lines.append(f"• {esc(item['name'])} — {money(item['price_rub'])}")
        lines.append(f"Сумма: {money(order['subtotal'])}")
        if int(order["discount"]) > 0:
            promo = f" «{esc(order['promo_code'])}»" if order["promo_code"] else ""
            lines.append(f"Скидка{promo}: −{money(order['discount'])}")
        lines.append(f"<b>Итого: {money(order['total'])}</b>")
        if order["promo_code"]:
            lines.append(f"Промокод: {esc(order['promo_code'])}")
        if order["payment_id"]:
            lines.append(f"Платёж: <code>{esc(order['payment_id'])}</code>")
        rows: list[list[InlineKeyboardButton]] = []
        if order["status"] == "pending":
            rows.append([btn("✅ Отметить оплаченным", f"adm:paid:{order_id}")])
            rows.append([btn("✖️ Отменить заказ", f"adm:cancel:{order_id}")])
        elif order["status"] == "paid":
            rows.append([btn("📤 Отправить ссылки пользователю", f"adm:deliver:{order_id}")])
        rows.append([btn("🔄 Обновить", f"adm:order:{order_id}"), btn("⬅️ К заказам", "adm:orders:0")])
        rows.append([btn("🏠 Админ-меню", "adm:menu")])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    @router.callback_query(F.data == "adm:menu")
    async def cb_adm_menu(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        await edit_screen(callback, admin_menu_text(), admin_menu_kb())

    @router.callback_query(F.data == "adm:products")
    async def cb_adm_products(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = products_edit_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "adm:reload")
    async def cb_adm_reload(callback: CallbackQuery) -> None:
        try:
            payload = json.loads(catalog_path.read_text(encoding="utf-8"))
            cats, prods = db.import_catalog(payload)
        except Exception as exc:
            log.exception("Catalog reload failed")
            await callback.answer(f"Не удалось: {exc}"[:190], show_alert=True)
            return
        await callback.answer(f"Каталог обновлён: разделов {cats}, товаров {prods}.", show_alert=True)
        await edit_screen(callback, admin_menu_text(), admin_menu_kb())

    @router.callback_query(F.data.startswith("adm:orders:"))
    async def cb_adm_orders(callback: CallbackQuery) -> None:
        try:
            page = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            page = 1
        per_page = 8
        total = db.count_orders()
        pages = max(1, math.ceil(total / per_page))
        page = min(max(1, page), pages)
        orders = db.get_recent_orders(limit=per_page, offset=(page - 1) * per_page)
        await callback.answer()
        if not orders:
            await edit_screen(
                callback,
                "Заказов пока нет.",
                InlineKeyboardMarkup(inline_keyboard=[[btn("🏠 Админ-меню", "adm:menu")]]),
            )
            return
        lines = [f"📦 <b>Заказы</b> · страница {page} из {pages}", SEP]
        rows: list[list[InlineKeyboardButton]] = []
        for order in orders:
            username = (order["username"] if order["username"] else "") or ""
            who = f"@{esc(username)}" if username else esc(order["first_name"] or f"id {order['user_id']}")
            lines.append(
                f"#{int(order['id'])} · {order_status_label(order['status'])} · "
                f"{money(order['total'])} · {who} · {format_dt(order['created_at'])}"
            )
            rows.append(
                [
                    btn(
                        f"#{int(order['id'])} · {order_status_label(order['status'])} · {money(order['total'])}",
                        f"adm:order:{int(order['id'])}",
                    )
                ]
            )
        if pages > 1:
            nav: list[InlineKeyboardButton] = []
            if page > 1:
                nav.append(btn("‹ Назад", f"adm:orders:{page - 1}"))
            nav.append(btn(f"{page} / {pages}", "noop"))
            if page < pages:
                nav.append(btn("Вперёд ›", f"adm:orders:{page + 1}"))
            rows.append(nav)
        rows.append([btn("🏠 Админ-меню", "adm:menu")])
        await edit_screen(callback, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))

    @router.callback_query(F.data.startswith("adm:order:"))
    async def cb_adm_order(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        screen = order_admin_screen(order_id)
        if not screen:
            await callback.answer("Заказ не найден", show_alert=True)
            return
        await callback.answer()
        await edit_screen(callback, screen[0], screen[1])

    @router.callback_query(F.data.startswith("adm:paid:"))
    async def cb_adm_paid(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        ok = await activate_order(callback.bot, db, settings, content, order_id, payment_id=None)
        if ok:
            await callback.answer("Заказ отмечен оплаченным, ссылки отправлены.")
        else:
            await callback.answer("Заказ уже оплачен или отменён.", show_alert=True)
        screen = order_admin_screen(order_id)
        if screen:
            await edit_screen(callback, screen[0], screen[1])

    @router.callback_query(F.data.startswith("adm:cancel:"))
    async def cb_adm_cancel(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        ok = db.cancel_order(order_id)
        await callback.answer("Заказ отменён." if ok else "Нельзя отменить: заказ уже оплачен или отменён.")
        screen = order_admin_screen(order_id)
        if screen:
            await edit_screen(callback, screen[0], screen[1])

    @router.callback_query(F.data.startswith("adm:deliver:"))
    async def cb_adm_deliver(callback: CallbackQuery) -> None:
        try:
            order_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Кнопка устарела", show_alert=True)
            return
        order = db.get_order(order_id)
        if not order or order["status"] != "paid":
            await callback.answer("Отправить ссылки можно только по оплаченному заказу.", show_alert=True)
            return
        try:
            sent = await send_order_links(callback.bot, db, settings, content, order_id)
        except Exception:
            log.exception("Admin resend failed for order #%s", order_id)
            await callback.answer("Не удалось отправить ссылки.", show_alert=True)
            return
        await callback.answer(f"Отправлено сообщений: {sent}." if sent else "Ссылки не отправлены.")

    # ---------- discounts and promo admin panel ----------

    def admin_cancel_kb() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[[btn("✖️ Отмена", "adm:menu", style="danger")]]
        )

    def products_edit_screen() -> tuple[str, InlineKeyboardMarkup]:
        products = db.list_products(active_only=False, limit=100)
        rows: list[list[InlineKeyboardButton]] = []
        for product in products[:20]:
            rows.append(
                [
                    btn(
                        f"{esc(str(product['name']))[:30]} · {money(product['price_rub'])}",
                        f"adm:price:{int(product['id'])}",
                    )
                ]
            )
        rows.append(
            [btn("🔄 Обновить из JSON", "adm:reload"), btn("🏠 Админ-меню", "adm:menu")]
        )
        return product_listing(), InlineKeyboardMarkup(inline_keyboard=rows)

    def discounts_screen() -> tuple[str, InlineKeyboardMarkup]:
        global_pct = db.get_global_discount()
        levels = db.list_bulk_discounts()
        lines = [
            "💸 <b>Скидки</b>",
            SEP,
            f"Общая скидка: <b>{global_pct}%</b>",
            "",
            "<b>Оптовые скидки</b>",
        ]
        if not levels:
            lines.append("Уровни пока не настроены.")
        for lv in levels:
            lines.append(
                f"• от {int(lv['min_items'])} приложений — <b>{int(lv['percent'])}%</b>"
            )
        lines += ["", "Скидки суммируются с промокодом (но не более 99%)."]
        rows: list[list[InlineKeyboardButton]] = [
            [btn(f"🌐 Изменить общую скидку ({global_pct}%)", "adm:global:set")]
        ]
        for lv in levels:
            lid = int(lv["id"])
            rows.append(
                [
                    btn(
                        f"✏️ от {int(lv['min_items'])} шт — {int(lv['percent'])}%",
                        f"adm:bulk:edit:{lid}",
                    ),
                    btn("❌", f"adm:bulk:del:{lid}", style="danger"),
                ]
            )
        rows.append(
            [btn("➕ Добавить оптовую скидку", "adm:bulk:add", style="success")]
        )
        rows.append(
            [btn("🎟 Промокоды", "adm:promos"), btn("🏠 Админ-меню", "adm:menu")]
        )
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def promo_limit_text(promo) -> str:
        columns = promo.keys()
        limit_type = str(promo["limit_type"] or "uses") if "limit_type" in columns else "uses"
        if limit_type == "until":
            expires = str(promo["expires_at"] or "") if "expires_at" in columns else ""
            return f"до {format_dt(expires)}" if expires else "срок не задан"
        max_uses = promo["max_uses"]
        limit_desc = f"из {int(max_uses)}" if max_uses is not None else "без лимита"
        return f"активаций {int(promo['used_count'])} {limit_desc}"

    def promos_screen() -> tuple[str, InlineKeyboardMarkup]:
        promos = db.list_promos(limit=50)
        lines = ["🎟 <b>Промокоды</b>", SEP]
        if not promos:
            lines.append("Промокодов пока нет.")
        for promo in promos:
            status = "вкл" if promo["is_active"] else "выкл"
            lines.append(
                f"• <code>{esc(promo['code'])}</code> — {int(promo['percent'])}% · "
                f"{status} · {promo_limit_text(promo)}"
            )
        rows: list[list[InlineKeyboardButton]] = [
            [btn("➕ Создать промокод", "adm:promo:new", style="success")]
        ]
        for promo in promos[:15]:
            code = str(promo["code"])
            toggle_cb = f"adm:promo:toggle:{code}"
            delete_cb = f"adm:promo:del:{code}"
            if len(toggle_cb.encode("utf-8")) > 64 or len(delete_cb.encode("utf-8")) > 64:
                continue
            rows.append(
                [
                    btn(
                        f"{'⏸' if promo['is_active'] else '▶️'} {code}",
                        toggle_cb,
                    ),
                    btn("❌", delete_cb, style="danger"),
                ]
            )
        rows.append(
            [btn("💸 Скидки", "adm:discounts"), btn("🏠 Админ-меню", "adm:menu")]
        )
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    def parse_promo_expiry(raw: str) -> str | None:
        text = raw.strip().lower()
        if text.isdigit():
            days = int(text)
            if 1 <= days <= 3650:
                return to_iso(utcnow() + timedelta(days=days))
            return None
        for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt).replace(
                    hour=23, minute=59, second=59, tzinfo=timezone.utc
                )
            except ValueError:
                continue
            return to_iso(dt) if dt > utcnow() else None
        return None

    @router.callback_query(F.data == "adm:discounts")
    async def cb_adm_discounts(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = discounts_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "adm:promos")
    async def cb_adm_promos(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.answer()
        text, kb = promos_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("adm:price:"))
    async def cb_adm_price(callback: CallbackQuery, state: FSMContext) -> None:
        try:
            product_id = int(callback.data.split(":")[2])
        except (ValueError, IndexError):
            await callback.answer("Неверный товар", show_alert=True)
            return
        product = db.get_product(product_id)
        if not product:
            await callback.answer("Товар не найден", show_alert=True)
            return
        await state.clear()
        await state.set_state(AdminForm.waiting_price)
        await state.update_data(product_id=product_id)
        await callback.answer()
        await edit_screen(
            callback,
            f"Введите новую цену для #{product_id} «{esc(product['name'])}» "
            f"(сейчас {money(product['price_rub'])}):",
            admin_cancel_kb(),
        )

    @router.callback_query(F.data == "adm:global:set")
    async def cb_adm_global_set(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(AdminForm.waiting_global)
        await callback.answer()
        await edit_screen(
            callback,
            "Введите общую скидку в процентах (0–99, 0 — отключить):",
            admin_cancel_kb(),
        )

    @router.callback_query(F.data == "adm:bulk:add")
    async def cb_adm_bulk_add(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(AdminForm.waiting_bulk)
        await callback.answer()
        await edit_screen(
            callback,
            "Введите минимальное количество приложений и процент через пробел. "
            "Например: <code>2 5</code> — от 2 приложений скидка 5%.",
            admin_cancel_kb(),
        )

    @router.callback_query(F.data.startswith("adm:bulk:edit:"))
    async def cb_adm_bulk_edit(callback: CallbackQuery, state: FSMContext) -> None:
        try:
            level_id = int(callback.data.split(":")[3])
        except (ValueError, IndexError):
            await callback.answer("Неверный уровень", show_alert=True)
            return
        level = next((x for x in db.list_bulk_discounts() if int(x["id"]) == level_id), None)
        if not level:
            await callback.answer("Уровень не найден", show_alert=True)
            return
        await state.clear()
        await state.set_state(AdminForm.waiting_bulk)
        await state.update_data(bulk_min_items=int(level["min_items"]))
        await callback.answer()
        await edit_screen(
            callback,
            f"Введите новый процент для оптовой скидки от {int(level['min_items'])} шт "
            f"(сейчас {int(level['percent'])}%):",
            admin_cancel_kb(),
        )

    @router.callback_query(F.data.startswith("adm:bulk:del:"))
    async def cb_adm_bulk_del(callback: CallbackQuery, state: FSMContext) -> None:
        try:
            level_id = int(callback.data.split(":")[3])
        except (ValueError, IndexError):
            await callback.answer("Неверный уровень", show_alert=True)
            return
        await state.clear()
        ok = db.delete_bulk_discount(level_id)
        await callback.answer("Удалено" if ok else "Уровень не найден")
        text, kb = discounts_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data == "adm:promo:new")
    async def cb_adm_promo_new(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(AdminForm.promo_code)
        await callback.answer()
        await edit_screen(
            callback,
            "Введите код промокода (латиница/цифры/дефис, до 32 символов):",
            admin_cancel_kb(),
        )

    @router.callback_query(AdminForm.promo_type, F.data.startswith("adm:promo:type:"))
    async def cb_adm_promo_type(callback: CallbackQuery, state: FSMContext) -> None:
        kind = callback.data.rsplit(":", 1)[-1]
        data = await state.get_data()
        if not data.get("promo_code") or data.get("promo_percent") is None:
            await state.clear()
            await callback.answer("Сессия истекла, начните заново", show_alert=True)
            return
        if kind == "uses":
            await state.set_state(AdminForm.promo_limit_uses)
            prompt = "Введите количество активаций (целое число от 1):"
        else:
            await state.set_state(AdminForm.promo_limit_until)
            prompt = "Введите срок действия: количество дней (например, 7) или дату ДД.ММ.ГГГГ:"
        await callback.answer()
        await edit_screen(callback, prompt, admin_cancel_kb())

    @router.callback_query(F.data.startswith("adm:promo:toggle:"))
    async def cb_adm_promo_toggle(callback: CallbackQuery, state: FSMContext) -> None:
        code = callback.data.split(":", 3)[3]
        promo = db.get_promo(code)
        if not promo:
            await callback.answer("Промокод не найден", show_alert=True)
            return
        db.set_promo_active(code, not bool(promo["is_active"]))
        await callback.answer("Статус изменён")
        text, kb = promos_screen()
        await edit_screen(callback, text, kb)

    @router.callback_query(F.data.startswith("adm:promo:del:"))
    async def cb_adm_promo_del(callback: CallbackQuery, state: FSMContext) -> None:
        code = callback.data.split(":", 3)[3]
        ok = db.delete_promo(code)
        await callback.answer("Удалено" if ok else "Промокод не найден")
        text, kb = promos_screen()
        await edit_screen(callback, text, kb)

    @router.message(AdminForm.waiting_price, F.text, ~F.text.startswith("/"))
    async def adm_price_step(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        product_id = int(data.get("product_id") or 0)
        raw = (message.text or "").replace("\u00a0", " ").replace(" ", "")
        raw = raw.replace("₽", "").replace("руб.", "").replace("руб", "")
        if not raw.isdigit() or int(raw) > 1_000_000:
            await message.answer("Введите целую цену в рублях от 0 до 1 000 000:")
            return
        price = int(raw)
        if not db.update_product(product_id, price_rub=price):
            await state.clear()
            await message.answer("Товар не найден.")
            return
        await state.clear()
        await message.answer(f"✅ Цена товара #{product_id}: {money(price)}.")
        text, kb = products_edit_screen()
        await message.answer(text, reply_markup=kb)

    @router.message(AdminForm.waiting_global, F.text, ~F.text.startswith("/"))
    async def adm_global_step(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").strip().replace("%", "")
        if not raw.isdigit() or int(raw) > 99:
            await message.answer("Введите число от 0 до 99 (0 — отключить общую скидку):")
            return
        percent = int(raw)
        db.set_global_discount(percent)
        await state.clear()
        await message.answer(f"✅ Общая скидка: {percent}%.")
        text, kb = discounts_screen()
        await message.answer(text, reply_markup=kb)

    @router.message(AdminForm.waiting_bulk, F.text, ~F.text.startswith("/"))
    async def adm_bulk_step(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        text = (message.text or "").replace(",", " ")
        parts = [p for p in text.split() if p]
        existing_min = data.get("bulk_min_items")
        try:
            if existing_min:
                if len(parts) != 1 or not parts[0].rstrip("%").isdigit():
                    raise ValueError
                min_items = int(existing_min)
                percent = int(parts[0].rstrip("%"))
            else:
                if len(parts) != 2 or not all(p.rstrip("%").isdigit() for p in parts):
                    raise ValueError
                min_items = int(parts[0])
                percent = int(parts[1].rstrip("%"))
        except (TypeError, ValueError):
            hint = (
                "Введите новый процент одним числом, например: 7"
                if existing_min
                else "Введите два числа, например: 2 5"
            )
            await message.answer(f"Не понял формат. {hint}")
            return
        try:
            db.upsert_bulk_discount(min_items, percent)
        except ValueError as exc:
            await message.answer(f"Ошибка: {esc(exc)}")
            return
        await state.clear()
        await message.answer(f"✅ Оптовая скидка: от {min_items} шт — {percent}%.")
        text_screen, kb = discounts_screen()
        await message.answer(text_screen, reply_markup=kb)

    @router.message(AdminForm.promo_code, F.text, ~F.text.startswith("/"))
    async def adm_promo_code_step(message: Message, state: FSMContext) -> None:
        code = "".join((message.text or "").split()).upper()
        if (
            not (2 <= len(code) <= 32)
            or not code.isascii()
            or not all(ch.isalnum() or ch in "_-" for ch in code)
        ):
            await message.answer("Код должен быть от 2 до 32 символов: латиница, цифры, «_» или «-».")
            return
        await state.update_data(promo_code=code)
        await state.set_state(AdminForm.promo_percent)
        await message.answer(
            f"Промокод «{esc(code)}». Введите скидку в процентах (1–99):",
            reply_markup=admin_cancel_kb(),
        )

    @router.message(AdminForm.promo_percent, F.text, ~F.text.startswith("/"))
    async def adm_promo_percent_step(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").strip().replace("%", "")
        if not raw.isdigit() or not (1 <= int(raw) <= 99):
            await message.answer("Введите процент скидки от 1 до 99:")
            return
        await state.update_data(promo_percent=int(raw))
        await state.set_state(AdminForm.promo_type)
        await message.answer(
            "Выберите, чем ограничивать промокод:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [btn("🔢 По количеству активаций", "adm:promo:type:uses")],
                    [btn("📅 По сроку действия", "adm:promo:type:until")],
                    [btn("✖️ Отмена", "adm:menu", style="danger")],
                ]
            ),
        )

    @router.message(AdminForm.promo_limit_uses, F.text, ~F.text.startswith("/"))
    async def adm_promo_uses_step(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").strip()
        if not raw.isdigit() or int(raw) < 1:
            await message.answer("Введите целое количество активаций от 1:")
            return
        data = await state.get_data()
        try:
            code = db.upsert_promo(
                str(data.get("promo_code") or ""),
                int(data.get("promo_percent") or 0),
                max_uses=int(raw),
                limit_type="uses",
            )
        except ValueError as exc:
            await message.answer(f"Ошибка: {esc(exc)}")
            return
        await state.clear()
        await message.answer(f"✅ Промокод «{esc(code)}» создан: {data.get('promo_percent')}%, активаций: {int(raw)}.")
        text, kb = promos_screen()
        await message.answer(text, reply_markup=kb)

    @router.message(AdminForm.promo_limit_until, F.text, ~F.text.startswith("/"))
    async def adm_promo_until_step(message: Message, state: FSMContext) -> None:
        expires_at = parse_promo_expiry(message.text or "")
        if not expires_at:
            await message.answer("Введите количество дней (1–3650) или дату ДД.ММ.ГГГГ в будущем:")
            return
        data = await state.get_data()
        try:
            code = db.upsert_promo(
                str(data.get("promo_code") or ""),
                int(data.get("promo_percent") or 0),
                limit_type="until",
                expires_at=expires_at,
            )
        except ValueError as exc:
            await message.answer(f"Ошибка: {esc(exc)}")
            return
        await state.clear()
        await message.answer(
            f"✅ Промокод «{esc(code)}» создан: {data.get('promo_percent')}%, "
            f"действует до {format_dt(expires_at)}."
        )
        text, kb = promos_screen()
        await message.answer(text, reply_markup=kb)

    return router
