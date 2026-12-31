from __future__ import annotations

import logging
import re
from typing import Any

from aiogram import Bot
from aiogram.types import LinkPreviewOptions

from apple_accounts import group_items_by_apple_account, normalize_account_key
from config import Settings
from db import Database
from utils import esc, format_dt

log = logging.getLogger(__name__)

_CODE_RE = re.compile(r"^\d{6}$")


def normalize_verification_code(value: str | None) -> str:
    """Оставляет только цифры кода Apple (6 цифр), допуская пробелы и дефисы."""
    clean = re.sub(r"[\s\-]+", "", str(value or "").strip())
    return clean if _CODE_RE.match(clean) else ""


def _admin_user_line(request) -> str:
    user_id = int(request["user_id"])
    username = ""
    first_name = ""
    try:
        username = str(request["username"] or "")
        first_name = str(request["first_name"] or "")
    except (KeyError, IndexError):
        pass
    if username:
        return f"@{esc(username)} · id <code>{user_id}</code>"
    if first_name:
        return f"{esc(first_name)} · id <code>{user_id}</code>"
    return f"id <code>{user_id}</code>"


def build_admin_code_request_text(
    db: Database, settings: Settings, request_id: int
) -> str:
    request = db.get_code_request(request_id)
    if not request:
        return f"Заявка на код #{int(request_id)} не найдена."
    order = db.get_order(int(request["order_id"]))
    items = db.get_order_items(int(request["order_id"])) if order else []
    account = str(request["apple_account"] or "").strip()
    if account and items:
        groups = group_items_by_apple_account(items, settings)
        key = normalize_account_key(account)
        matching = [g for g in groups if g.key == key]
        if matching:
            items = matching[0].items
    names = ", ".join(str(item["name"]) for item in items) or "—"
    user = db.get_user(int(request["user_id"]))
    username = str(user["username"] or "") if user is not None else ""
    first_name = str(user["first_name"] or "") if user is not None else ""
    who = _admin_user_line(
        {
            "user_id": int(request["user_id"]),
            "username": username,
            "first_name": first_name,
        }
    )
    lines = [
        "🔐 <b>Запрос кода подтверждения Apple ID</b>",
        f"<b>Заявка №{int(request['id'])}</b> · заказ #{int(request['order_id'])}",
        f"Apple ID: <code>{esc(account or 'не указан')}</code>",
        f"Приложения: {esc(names)}",
        f"Пользователь: {who}",
        f"Запрошен: {format_dt(request['created_at'])}",
    ]
    if request["expires_at"]:
        lines.append(f"Действует до: {format_dt(request['expires_at'])}")
    status = str(request["status"] or "pending")
    if status == "fulfilled":
        lines.append(f"✅ Код уже передан · {format_dt(request['sent_at'])}")
    elif status == "expired":
        lines.append("⌛ Срок заявки истёк — нужен новый запрос от покупателя.")
    else:
        lines += [
            "",
            "✍️ Просто <b>ответьте на это сообщение</b> кодом из 6 цифр.",
            f"Или командой: <code>/code {int(request['id'])} 123456</code>",
        ]
    return "\n".join(lines)


async def notify_admins_code_request(
    bot: Bot | None,
    db: Database,
    settings: Settings,
    request_id: int,
) -> bool:
    if bot is None or not settings.admin_ids:
        return False
    text = build_admin_code_request_text(db, settings, request_id)
    sent_any = False
    for admin_id in settings.admin_ids:
        try:
            sent = await bot.send_message(
                int(admin_id),
                text,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            sent_any = True
            message_id = getattr(sent, "message_id", None)
            if message_id:
                chat = getattr(sent, "chat", None)
                chat_id = getattr(chat, "id", admin_id) or admin_id
                db.add_code_request_message(
                    request_id, int(admin_id), int(chat_id), int(message_id)
                )
        except Exception:
            log.exception("Could not notify admin %s about code request", admin_id)
    return sent_any


async def refresh_admin_code_messages(
    bot: Bot | None,
    db: Database,
    settings: Settings,
    request_id: int,
) -> None:
    if bot is None:
        return
    text = build_admin_code_request_text(db, settings, request_id)
    for mapping in db.get_code_request_messages(request_id):
        try:
            await bot.edit_message_text(
                chat_id=int(mapping["chat_id"]),
                message_id=int(mapping["message_id"]),
                text=text,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except Exception:
            log.debug("Could not update admin message for request #%s", request_id, exc_info=True)


def fulfillment_error_text(status: str, request_id: int) -> str:
    if status == "expired":
        return (
            f"⌛ Заявка №{int(request_id)} истекла — попросите пользователя запросить код заново."
        )
    if status == "closed":
        return (
            f"Заявка №{int(request_id)} уже неактуальна — по ней создана новая заявка."
        )
    if status == "missing":
        return "Заявка на код не найдена."
    return "Не удалось сохранить код. Проверьте формат."


def fulfillment_success_text(request, updated: bool = False) -> str:
    verb = "обновлён" if updated else "сохранён"
    account = str(request["apple_account"] or "не указан")
    code = str(request["code_value"] or "")
    return (
        f"✅ Код {verb} для заявки №{int(request['id'])} "
        f"(заказ #{int(request['order_id'])}, Apple ID {esc(account)}): "
        f"<code>{esc(code)}</code>.\n"
        "Покупатель увидит его на странице заказа."
    )


def public_code_state(row) -> dict[str, Any]:
    if row is None:
        return {
            "request_id": None,
            "status": "none",
            "code": "",
            "requested_at": "",
            "requested_at_text": "",
            "sent_at": "",
            "expires_at": "",
            "expires_at_text": "",
        }
    status = str(row["status"] or "pending")
    return {
        "request_id": int(row["id"]),
        "status": status,
        "code": str(row["code_value"] or "") if status == "fulfilled" else "",
        "requested_at": str(row["created_at"] or ""),
        "requested_at_text": format_dt(row["created_at"]) if row["created_at"] else "",
        "sent_at": str(row["sent_at"] or ""),
        "expires_at": str(row["expires_at"] or ""),
        "expires_at_text": format_dt(row["expires_at"]) if row["expires_at"] else "",
    }
