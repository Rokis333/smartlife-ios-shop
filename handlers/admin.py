from __future__ import annotations

import json
import logging
import math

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
from utils import esc, format_dt, is_http_url, money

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
    """Срабатывает, если админ ответил (reply) на уведомление об обращении в поддержку."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(self, message: Message) -> bool | dict:
        reply = getattr(message, "reply_to_message", None)
        chat = getattr(message, "chat", None)
        if not reply or not chat:
            return False
        ticket = self.db.find_support_request(int(chat.id), int(reply.message_id))
        if not ticket:
            return False
        return {"support_ticket": ticket}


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
                [btn("📦 Заказы", "adm:orders:0"), btn("🛍 Товары", "adm:products")],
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
        message: Message, state: FSMContext, support_ticket
    ) -> None:
        await state.clear()
        user_id = int(support_ticket["user_id"])
        text = (message.text or "").strip()
        if not text:
            await message.answer("Отправьте ответ пользователю текстом.")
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
    async def cb_adm_menu(callback: CallbackQuery) -> None:
        await callback.answer()
        await edit_screen(callback, admin_menu_text(), admin_menu_kb())

    @router.callback_query(F.data == "adm:products")
    async def cb_adm_products(callback: CallbackQuery) -> None:
        await callback.answer()
        await edit_screen(
            callback,
            product_listing(),
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [btn("🔄 Обновить из JSON", "adm:reload")],
                    [btn("🏠 Админ-меню", "adm:menu")],
                ]
            ),
        )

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

    return router
