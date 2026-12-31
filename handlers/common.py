from __future__ import annotations

from pathlib import Path

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

BASE_DIR = Path(__file__).resolve().parents[1]
MAIN_MENU_PHOTO = BASE_DIR / "assets" / "main_menu.jpg"
CATALOG_PHOTO = BASE_DIR / "assets" / "catalog.jpg"


async def edit_screen(
    callback: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None
) -> None:
    message = callback.message
    if getattr(message, "photo", None):
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer(text, reply_markup=kb)
        return
    try:
        await message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def send_photo_screen(
    message: Message,
    photo_path: Path,
    caption: str,
    kb: InlineKeyboardMarkup | None = None,
) -> None:
    await message.answer_photo(
        FSInputFile(str(photo_path)),
        caption=(caption or "")[:1024],
        reply_markup=kb,
    )


async def show_photo_screen(
    callback: CallbackQuery,
    photo_path: Path,
    caption: str,
    kb: InlineKeyboardMarkup | None = None,
) -> None:
    message = callback.message
    capped = (caption or "")[:1024]
    if getattr(message, "photo", None):
        try:
            await message.edit_media(
                media=InputMediaPhoto(
                    media=FSInputFile(str(photo_path)),
                    caption=capped,
                ),
                reply_markup=kb,
            )
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
    try:
        await message.delete()
    except Exception:
        pass
    bot = callback.bot or getattr(message, "bot", None)
    await bot.send_photo(
        chat_id=message.chat.id,
        photo=FSInputFile(str(photo_path)),
        caption=capped,
        reply_markup=kb,
    )
