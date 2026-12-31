from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from db import Database

log = logging.getLogger(__name__)


class UserSyncMiddleware(BaseMiddleware):
    """Создаёт/обновляет запись пользователя перед обработкой любого события."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None and not getattr(user, "is_bot", False):
            try:
                self.db.ensure_user(user.id, user.username or "", user.first_name or "")
            except Exception:
                log.exception("Failed to sync user %s", getattr(user, "id", "?"))
        return await handler(event, data)
