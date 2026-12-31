import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from config import Content, Settings
from db import Database
from handlers.catalog import build_catalog_router
from handlers.common import (
    CATALOG_PHOTO,
    MAIN_MENU_PHOTO,
    PAID_ORDER_PHOTO,
    edit_screen,
    send_photo_screen,
    show_photo_screen,
)

ROOT = Path(__file__).resolve().parents[1]


class FakeState:
    def __init__(self):
        self.state = None

    async def set_state(self, state):
        self.state = state

    async def clear(self):
        self.state = None


class FakeBot:
    def __init__(self):
        self.sent_photos = []

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None):
        self.sent_photos.append(
            {
                "chat_id": chat_id,
                "photo": photo,
                "caption": caption,
                "reply_markup": reply_markup,
            }
        )


class FakeMessage:
    def __init__(self, text="", user_id=10, chat_id=10, photo=None, bot=None):
        self.text = text
        self.caption = None
        self.photo = photo
        self.from_user = SimpleNamespace(
            id=user_id, username="buyer", full_name="Покупатель", first_name="Покупатель"
        )
        self.bot = bot or FakeBot()
        self.chat = SimpleNamespace(id=chat_id)
        self.deleted = False
        self.answers = []
        self.photo_answers = []
        self.edits = []
        self.media_edits = []

    async def delete(self):
        self.deleted = True

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))

    async def edit_text(self, text, **kwargs):
        self.edits.append((text, kwargs))

    async def answer_photo(self, photo, caption=None, reply_markup=None):
        self.photo_answers.append(
            {"photo": photo, "caption": caption, "reply_markup": reply_markup}
        )

    async def edit_media(self, media, reply_markup=None):
        self.media_edits.append({"media": media, "reply_markup": reply_markup})


class FakeCallback:
    def __init__(self, data="menu", user_id=10, photo=None):
        self.data = data
        self.from_user = SimpleNamespace(
            id=user_id, username="buyer", full_name="Покупатель"
        )
        self.bot = FakeBot()
        self.message = FakeMessage("", user_id=user_id, photo=photo, bot=self.bot)
        self.answers = []

    async def answer(self, text="", **kwargs):
        self.answers.append((text, kwargs))


def make_db(tmp_path):
    db = Database(tmp_path / "photos.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    db.import_catalog(payload)
    return db


def handler_by_name(router, name):
    return next(
        h.callback
        for h in router.message.handlers + router.callback_query.handlers
        if getattr(h.callback, "__name__", "") == name
    )


def media_path(photo):
    path = getattr(photo, "path", None)
    return Path(path) if path is not None else Path(str(photo))


def test_photo_assets_exist():
    assert MAIN_MENU_PHOTO.is_file()
    assert CATALOG_PHOTO.is_file()
    assert PAID_ORDER_PHOTO.is_file()
    assert MAIN_MENU_PHOTO.stat().st_size > 0
    assert CATALOG_PHOTO.stat().st_size > 0
    assert PAID_ORDER_PHOTO.stat().st_size > 0
    assert MAIN_MENU_PHOTO == CATALOG_PHOTO
    assert PAID_ORDER_PHOTO != MAIN_MENU_PHOTO


def test_send_photo_screen_caps_caption():
    message = FakeMessage()
    asyncio.run(send_photo_screen(message, MAIN_MENU_PHOTO, "x" * 2000))
    assert len(message.photo_answers) == 1
    entry = message.photo_answers[0]
    assert media_path(entry["photo"]) == MAIN_MENU_PHOTO
    assert len(entry["caption"]) == 1024


def test_show_photo_screen_edits_photo_or_replaces_text():
    callback = FakeCallback(photo=SimpleNamespace(file_id="old"))
    asyncio.run(show_photo_screen(callback, CATALOG_PHOTO, "Каталог"))
    assert len(callback.message.media_edits) == 1
    media = callback.message.media_edits[0]["media"]
    assert media_path(media.media) == CATALOG_PHOTO
    assert media.caption == "Каталог"
    assert not callback.message.deleted

    callback_text = FakeCallback(photo=None)
    asyncio.run(show_photo_screen(callback_text, MAIN_MENU_PHOTO, "Главное меню"))
    assert callback_text.message.deleted
    assert len(callback_text.bot.sent_photos) == 1
    sent = callback_text.bot.sent_photos[0]
    assert media_path(sent["photo"]) == MAIN_MENU_PHOTO
    assert sent["caption"] == "Главное меню"


def test_edit_screen_replaces_photo_message_with_text():
    callback = FakeCallback(photo=SimpleNamespace(file_id="old"))
    asyncio.run(edit_screen(callback, "Текстовый экран"))
    assert callback.message.deleted
    assert callback.message.answers
    assert callback.message.answers[0][0] == "Текстовый экран"
    assert not callback.message.edits


def test_catalog_router_uses_main_photo_for_menu_and_catalog_photo(tmp_path):
    db = make_db(tmp_path)
    settings = Settings(public_base_url="")
    content = Content()
    router = build_catalog_router(db, settings, content, None)
    state = FakeState()

    cb_menu = handler_by_name(router, "cb_menu")
    menu_callback = FakeCallback("menu", photo=SimpleNamespace(file_id="old"))
    asyncio.run(cb_menu(menu_callback, state))
    menu_media = menu_callback.message.media_edits[0]["media"]
    assert media_path(menu_media.media) == MAIN_MENU_PHOTO

    cb_catalog = handler_by_name(router, "cb_catalog")
    catalog_callback = FakeCallback("catalog", photo=None)
    asyncio.run(cb_catalog(catalog_callback, state))
    assert len(catalog_callback.bot.sent_photos) == 1
    sent = catalog_callback.bot.sent_photos[0]
    assert media_path(sent["photo"]) == CATALOG_PHOTO
    assert "Каталог приложений" in sent["caption"]

    cmd_menu = handler_by_name(router, "cmd_menu")
    menu_message = FakeMessage("/menu")
    asyncio.run(cmd_menu(menu_message, state))
    assert len(menu_message.photo_answers) == 1
    assert media_path(menu_message.photo_answers[0]["photo"]) == MAIN_MENU_PHOTO

    cmd_catalog = handler_by_name(router, "cmd_catalog")
    catalog_message = FakeMessage("/catalog")
    asyncio.run(cmd_catalog(catalog_message, state))
    assert len(catalog_message.photo_answers) == 1
    assert media_path(catalog_message.photo_answers[0]["photo"]) == CATALOG_PHOTO
    db.close()
