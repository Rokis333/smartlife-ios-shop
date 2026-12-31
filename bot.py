from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from config import Content, Settings
from db import Database
from handlers.admin import build_admin_router
from handlers.cart import build_cart_router
from handlers.catalog import build_catalog_router
from handlers.orders import build_orders_router
from middlewares import UserSyncMiddleware
from payment_manager import PaymentManager
from services import payment_poller
from webapp import create_app, start_web_server

log = logging.getLogger(__name__)

USER_COMMANDS = [
    BotCommand(command="start", description="Открыть меню"),
    BotCommand(command="catalog", description="Каталог приложений"),
    BotCommand(command="cart", description="Корзина"),
    BotCommand(command="orders", description="Мои заказы"),
    BotCommand(command="profile", description="Профиль"),
    BotCommand(command="support", description="Поддержка"),
    BotCommand(command="paysupport", description="Помощь с оплатой"),
    BotCommand(command="cancel", description="Отменить ввод"),
]

ADMIN_COMMANDS = [
    BotCommand(command="admin", description="Админ-панель"),
    BotCommand(command="addproduct", description="Добавить товар"),
    BotCommand(command="products", description="Список товаров"),
    BotCommand(command="reload", description="Обновить каталог из JSON"),
    BotCommand(command="promo", description="Создать промокод"),
    BotCommand(command="code", description="Выдать код по ID заявки"),
]


def setup_logging(level: str) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        level=getattr(logging, (level or "INFO").upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        stream=sys.stdout,
    )


def load_catalog_startup(db: Database, path: Path) -> None:
    if not path.exists():
        log.warning("Catalog file not found: %s (using existing database)", path)
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        categories, products = db.import_catalog(payload)
    except Exception as exc:
        raise RuntimeError(f"Не удалось загрузить каталог {path}: {exc}") from exc
    log.info("Catalog loaded: categories=%s products=%s", categories, products)


async def set_commands(bot: Bot, settings: Settings) -> None:
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    if not settings.admin_ids:
        return
    combined: list[BotCommand] = []
    seen: set[str] = set()
    for command in USER_COMMANDS + ADMIN_COMMANDS:
        if command.command not in seen:
            seen.add(command.command)
            combined.append(command)
    for admin_id in settings.admin_ids:
        try:
            await bot.set_my_commands(combined, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception:
            log.warning("Could not set admin commands for %s", admin_id)


async def run(
    settings: Settings, content: Content, db: Database, manager: PaymentManager
) -> None:
    session = AiohttpSession(proxy=settings.proxy_url or None)
    bot = Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    sync_middleware = UserSyncMiddleware(db)
    dp.message.middleware(sync_middleware)
    dp.callback_query.middleware(sync_middleware)

    dp.include_router(build_admin_router(db, settings, content, settings.catalog_path))
    dp.include_router(build_cart_router(db, settings, content, manager))
    dp.include_router(build_orders_router(db, settings, content))
    dp.include_router(build_catalog_router(db, settings, content, manager))

    poller_task: asyncio.Task | None = None
    web_runner = None
    try:
        me = await bot.get_me()
        log.info("Bot started: @%s", me.username)
        await set_commands(bot, settings)
        if settings.web_host and settings.web_port:
            try:
                web_app = create_app(db, settings, content, bot=bot)
                web_runner = await start_web_server(web_app, settings.web_host, settings.web_port)
            except Exception:
                log.exception("Web server failed to start")
        await bot.delete_webhook(drop_pending_updates=False)
        if settings.payment_mode == "live":
            poller_task = asyncio.create_task(
                payment_poller(bot, db, settings, content, manager)
            )
        methods = ", ".join(manager.available_methods("telegram")) or "нет"
        log.info("Mode: %s. Telegram payment methods: %s. Polling started.", settings.payment_mode, methods)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        if web_runner is not None:
            await web_runner.cleanup()
        if poller_task is not None:
            poller_task.cancel()
            try:
                await poller_task
            except (asyncio.CancelledError, Exception):
                pass
        await manager.close()
        await bot.session.close()
        db.close()


def main() -> int:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"Ошибка настроек: {exc}")
        return 1
    setup_logging(settings.log_level)
    errors = settings.validate()
    if errors:
        print("\nПроверьте файл .env:")
        for error in errors:
            print(f" - {error}")
        if not settings.bot_token:
            print("\nПодсказка: скопируйте .env.example в .env и заполните BOT_TOKEN и ADMIN_IDS.")
        return 1
    try:
        content = Content.load(settings.content_path)
    except Exception as exc:
        print(f"Не удалось прочитать {settings.content_path}: {exc}")
        return 1
    try:
        db = Database(settings.db_path)
        load_catalog_startup(db, settings.catalog_path)
    except Exception as exc:
        print(f"Ошибка запуска базы или каталога: {exc}")
        return 1
    manager = PaymentManager(settings)
    if settings.payment_mode == "live" and not manager.available_methods("telegram"):
        print("Для PAYMENT_MODE=live не настроен ни один способ оплаты для Telegram.")
        print("Проверьте PLATEGA_MERCHANT_ID/PLATEGA_SECRET, CRYPTOBOT_TOKEN и STARS_PER_RUB.")
        manager.close()
        db.close()
        return 1
    try:
        asyncio.run(run(settings, content, db, manager))
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")
    except Exception as exc:
        log.exception("Bot stopped with error")
        print(f"\nБот остановлен из-за ошибки: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
