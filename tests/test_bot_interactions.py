from datetime import datetime, timezone
from itertools import count
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, EditMessageText, SendMessage
from aiogram.types import Message, Update

from app.bot import create_bot_dispatcher
from app.processor import OfferProcessor


class TelegramChat:
    def __init__(self, settings, db):
        self.bot, self.dp = create_bot_dispatcher(settings, db)
        self.user_id = settings.admin_telegram_user_id
        self.ids = count(1)
        self.messages = {}
        self.bot.session.make_request = AsyncMock(side_effect=self._request)

    def _message(self, text, *, message_id=None, user_id=None, markup=None):
        return {
            "message_id": next(self.ids) if message_id is None else message_id,
            "date": 1780000000,
            "chat": {"id": self.user_id, "type": "private"},
            "from": {"id": user_id or self.bot.id, "is_bot": user_id is None, "first_name": "Test"},
            "text": text,
            "reply_markup": markup.model_dump(exclude_none=True) if markup else None,
        }

    async def _request(self, bot, method, **kwargs):
        if isinstance(method, SendMessage):
            message = self._message(method.text, markup=method.reply_markup)
            self.messages[message["message_id"]] = message
            return Message.model_validate(message, context={"bot": bot})
        if isinstance(method, EditMessageText):
            self.messages[method.message_id] = self._message(
                method.text, message_id=method.message_id, markup=method.reply_markup,
            )
        if isinstance(method, EditMessageReplyMarkup):
            self.messages[method.message_id]["reply_markup"] = (
                method.reply_markup.model_dump(exclude_none=True) if method.reply_markup else None
            )
        return True

    async def say(self, text):
        update = Update.model_validate({
            "update_id": next(self.ids), "message": self._message(text, user_id=self.user_id),
        })
        await self.dp.feed_update(self.bot, update)
        return max(self.messages)

    async def tap(self, message_id, data, *, user_id=None, stale=False):
        message = self.messages[message_id]
        if not stale:
            assert data in self.buttons(message_id)
        update = Update.model_validate({
            "update_id": next(self.ids), "callback_query": {
                "id": str(next(self.ids)), "chat_instance": "private-chat", "data": data,
                "from": {"id": user_id or self.user_id, "is_bot": False, "first_name": "Test"},
                "message": message,
            },
        })
        await self.dp.feed_update(self.bot, update)
        return max(self.messages)

    def buttons(self, message_id):
        markup = self.messages[message_id]["reply_markup"]
        return {b.get("callback_data") or b.get("url") for row in markup["inline_keyboard"] for b in row}


@pytest.fixture
async def chat(sample_settings, tmp_db):
    conversation = TelegramChat(sample_settings, tmp_db)
    try:
        yield conversation
    finally:
        await conversation.bot.session.close()
        await conversation.dp.storage.close()

async def test_guided_creation_still_supports_monitors_without_a_price_limit(chat, tmp_db):
    menu = await chat.say("/start")
    await chat.tap(menu, "menu:add")
    price_prompt = await chat.say("Console PS5 Slim")
    receipt = await chat.tap(price_prompt, "menu:skip_price")
    monitor, = await tmp_db.list_monitors()
    assert monitor.name == "Console PS5 Slim"
    assert monitor.target_price_cents is None
    assert "criado com sucesso" in chat.messages[receipt]["text"]



async def test_menu_navigates_pages_sources_and_monitor_controls(chat, tmp_db):
    for i in range(9):
        await tmp_db.add_monitor(f"Console {i + 1}", 250000, ["console"])
    await tmp_db.add_or_update_source(-1001234567890, "Ofertas & Promoções")
    menu = await chat.say("/menu")
    assert await chat.tap(menu, "menu:sources") == menu
    assert "Ofertas &amp; Promoções" in chat.messages[menu]["text"]
    await chat.tap(menu, "menu:home")
    await chat.tap(menu, "menu:list")
    assert "mon:open:9" not in chat.buttons(menu)
    await chat.tap(menu, "mon:page:1")
    assert "mon:open:9" in chat.buttons(menu)
    assert "mon:open:1" not in chat.buttons(menu)
    await chat.tap(menu, "mon:open:9")
    await chat.tap(menu, "mon:pause:9")
    assert not (await tmp_db.get_monitor(9)).is_active
    await chat.tap(menu, "mon:stats:9")
    assert "ESTATÍSTICAS DO MONITOR #9" in chat.messages[menu]["text"]
    await chat.tap(menu, "mon:open:9")
    await chat.tap(menu, "mon:resume:9")
    assert (await tmp_db.get_monitor(9)).is_active


async def test_price_editor_validates_cancels_and_clears_limit(chat, tmp_db):
    monitor_id = await tmp_db.add_monitor("PS5", 250000, ["ps5"])
    menu = await chat.say(f"/show {monitor_id}")
    prompt = await chat.tap(menu, f"mon:price:{monitor_id}")
    error = await chat.say("preço inválido")
    assert "maior que zero" in chat.messages[error]["text"]
    report = await chat.say("R$ 2.199,90")
    assert (await tmp_db.get_monitor(monitor_id)).target_price_cents == 219990
    await chat.tap(prompt, "menu:skip_price", stale=True)
    assert (await tmp_db.get_monitor(monitor_id)).target_price_cents == 219990
    cancel = await chat.tap(report, f"mon:price:{monitor_id}")
    await chat.tap(cancel, "menu:cancel")
    await chat.say("100")
    assert (await tmp_db.get_monitor(monitor_id)).target_price_cents == 219990
    prompt = await chat.tap(cancel, f"mon:price:{monitor_id}")
    await chat.tap(prompt, "menu:skip_price")
    assert (await tmp_db.get_monitor(monitor_id)).target_price_cents is None
    assert "Sem teto" in chat.messages[prompt]["text"]


async def test_alert_actions_open_monitor_and_ignore_without_losing_links(chat, tmp_db, sample_settings):
    monitor_id = await tmp_db.add_monitor("PS5", 250000, ["ps5"])
    await tmp_db.insert_inbox_message(
        chat_id=-1001234567890, chat_title="Promoções", message_id=77, sender_id=None,
        raw_text="Console PS5 <Slim>\nR$ 1.999,00\nhttps://www.kabum.com.br/produto/123",
        posted_at=datetime.now(timezone.utc).isoformat(),
    )
    processor = OfferProcessor(sample_settings, tmp_db, chat.bot)
    await processor.process_pending_inbox()
    await processor.process_pending_outbox()
    offer, = await tmp_db.get_recent_offers_for_monitor(monitor_id)
    alert = offer.notification_message_id
    original = chat.messages[alert]["text"]
    opened = await chat.tap(alert, f"offer:monitor:{offer.id}")
    assert opened != alert
    assert f"DETALHES DO MONITOR #{monitor_id}" in chat.messages[opened]["text"]
    await chat.tap(alert, f"ignore:{offer.id}", user_id=chat.user_id + 1)
    response = chat.bot.session.make_request.await_args.args[1]
    assert isinstance(response, AnswerCallbackQuery) and response.show_alert
    assert not (await tmp_db.get_offer(offer.id)).ignored_by_user
    await chat.tap(alert, f"ignore:{offer.id}")
    assert (await tmp_db.get_offer(offer.id)).ignored_by_user
    assert chat.messages[alert]["text"] == original
    assert chat.buttons(alert) == {
        "https://www.kabum.com.br/produto/123", "https://t.me/c/1234567890/77", f"offer:monitor:{offer.id}",
    }
