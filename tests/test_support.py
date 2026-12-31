import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from config import Content, Settings
from db import Database
from handlers.admin import ReplyToSupport, build_admin_router
from handlers.catalog import SupportForm, build_catalog_router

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
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        message_id = 500 + len(self.sent)
        self.sent.append({"chat_id": chat_id, "text": text, "kwargs": kwargs, "message_id": message_id})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=message_id)


class FakeMessage:
    def __init__(self, text, user_id=10, username="buyer", bot=None, message_id=70, chat_id=10, reply_to_message=None):
        self.text = text
        self.caption = None
        self.from_user = SimpleNamespace(
            id=user_id, username=username, full_name="Покупатель", first_name="Покупатель"
        )
        self.bot = bot or FakeBot()
        self.message_id = message_id
        self.chat = SimpleNamespace(id=chat_id)
        self.reply_to_message = reply_to_message
        self.answers = []
        self.edits = []

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))

    async def edit_text(self, text, **kwargs):
        self.edits.append((text, kwargs))


class FakeCallback:
    def __init__(self, data="support"):
        self.data = data
        self.from_user = SimpleNamespace(id=10, username="buyer", full_name="Покупатель")
        self.bot = FakeBot()
        self.message = FakeMessage("", user_id=10)
        self.answers = []

    async def answer(self, text="", **kwargs):
        self.answers.append((text, kwargs))


def make_db(tmp_path):
    db = Database(tmp_path / "support.db")
    payload = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    db.import_catalog(payload)
    return db


def handler_by_name(router, name):
    return next(
        h.callback
        for h in router.message.handlers + router.callback_query.handlers
        if getattr(h.callback, "__name__", "") == name
    )


def test_support_button_and_message_forwarding(tmp_path):
    db = make_db(tmp_path)
    settings = Settings(admin_ids=(999,), public_base_url="")
    content = Content()
    router = build_catalog_router(db, settings, content, None)
    state = FakeState()

    cb_support = handler_by_name(router, "cb_support")
    callback = FakeCallback()
    asyncio.run(cb_support(callback, state))
    assert state.state == SupportForm.waiting_message.state
    assert "Напишите вопрос следующим сообщением" in callback.message.edits[0][0]

    bot = FakeBot()
    user_message = FakeMessage("Помогите установить приложение", bot=bot, message_id=77)
    msg_support_request = handler_by_name(router, "msg_support_request")
    asyncio.run(msg_support_request(user_message, state))

    assert state.state is None
    assert any("Сообщение отправлено в поддержку" in text for text, _ in user_message.answers)
    assert len(bot.sent) == 1
    admin_msg = bot.sent[0]
    assert admin_msg["chat_id"] == 999
    assert "Обращение в поддержку" in admin_msg["text"]
    assert "Помогите установить приложение" in admin_msg["text"]
    assert "@buyer" in admin_msg["text"]
    assert "Ответьте на это сообщение" in admin_msg["text"]

    ticket = db.find_support_request(999, admin_msg["message_id"])
    assert ticket is not None
    assert int(ticket["user_id"]) == 10
    assert int(ticket["user_message_id"]) == 77
    db.close()


def test_admin_reply_to_support_message_reaches_user(tmp_path):
    db = make_db(tmp_path)
    settings = Settings(admin_ids=(999,), public_base_url="")
    content = Content()
    db.save_support_message(10, 77, 999, 999, 501)

    reply_filter = ReplyToSupport(db)
    matched = asyncio.run(
        reply_filter(
            SimpleNamespace(
                chat=SimpleNamespace(id=999),
                reply_to_message=SimpleNamespace(message_id=501),
            )
        )
    )
    assert isinstance(matched, dict)
    assert int(matched["support_ticket"]["user_id"]) == 10
    not_matched = asyncio.run(
        reply_filter(
            SimpleNamespace(
                chat=SimpleNamespace(id=999),
                reply_to_message=SimpleNamespace(message_id=502),
            )
        )
    )
    assert not not_matched

    admin_router = build_admin_router(db, settings, content, ROOT / "data" / "catalog.json")
    handler = handler_by_name(admin_router, "msg_reply_support")
    bot = FakeBot()
    admin_message = FakeMessage(
        "Попробуйте переустановить приложение",
        user_id=999,
        username="admin",
        bot=bot,
        message_id=90,
        chat_id=999,
        reply_to_message=SimpleNamespace(message_id=501),
    )
    asyncio.run(handler(admin_message, FakeState(), matched["support_ticket"]))

    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["chat_id"] == 10
    assert "Ответ поддержки" in sent["text"]
    assert "Попробуйте переустановить приложение" in sent["text"]
    assert any("Ответ отправлен пользователю" in text for text, _ in admin_message.answers)
    db.close()


def test_paysupport_command_opens_payment_support_form(tmp_path):
    db = make_db(tmp_path)
    settings = Settings(admin_ids=(999,), public_base_url="")
    content = Content()
    router = build_catalog_router(db, settings, content, None)
    handler = handler_by_name(router, "cmd_paysupport")
    state = FakeState()
    message = FakeMessage("/paysupport")
    asyncio.run(handler(message, state))

    assert state.state == SupportForm.waiting_message.state
    assert message.answers
    text, kwargs = message.answers[0]
    assert "Оплата и возврат" in text
    assert "звёздами Telegram" in text
    assert kwargs.get("reply_markup") is not None

    from bot import USER_COMMANDS

    assert any(command.command == "paysupport" for command in USER_COMMANDS)
    db.close()
