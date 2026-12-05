import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.methods import SendMessage

from app.main import _run_monitor
from app.monitor import TelegramMonitor
from app.processor import OfferProcessor


CHAT_ID = -1001234567890


async def _post(db, message_id, text):
    await db.insert_inbox_message(
        chat_id=CHAT_ID, chat_title="Promoções", message_id=message_id, sender_id=None,
        raw_text=text, posted_at=datetime.now(timezone.utc).isoformat(),
    )


def _bot():
    return SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=9000)))


async def test_first_price_notifies_once_without_false_price_drop(tmp_db, sample_settings):
    await tmp_db.add_monitor(name="PS5", target_price_cents=None, required_keywords=["ps5"])
    bot = _bot()
    processor = OfferProcessor(sample_settings, tmp_db, bot)
    url = "https://www.kabum.com.br/produto/123"
    # Oferta sem preço que já existia antes de exigir preço nos anúncios.
    await tmp_db.insert_offer(
        monitor_id=1, price_cents=None, normal_price_cents=None, store="Kabum", coupon=None,
        original_url=url, canonical_url=url, deal_fingerprint="legado", title="Console PS5",
        raw_message_id=1, raw_chat_id=CHAT_ID, raw_chat_title="Promoções",
        seen_at=datetime.now(timezone.utc).isoformat(),
    )
    for message_id, suffix in enumerate(("", "\nR$ 2.500,00", "\nR$ 2.500,00"), start=1):
        await _post(tmp_db, message_id, f"Console PS5\nhttps://www.kabum.com.br/produto/123{suffix}")
    await processor.process_pending_inbox()
    await processor.process_pending_outbox()

    offers = await tmp_db.get_recent_offers_for_monitor(1)
    assert [(offer.price_cents, offer.sightings_count) for offer in offers] == [(250000, 2)]
    bot.send_message.assert_awaited_once()
    priced = bot.send_message.await_args.kwargs
    assert "2.500,00" in priced["text"]
    assert "QUEDA DE PREÇO" not in priced["text"]
    assert priced["reply_markup"].inline_keyboard[-1][0].url == "https://t.me/c/1234567890/2"


async def test_community_links_are_neither_purchase_urls_nor_product_identity(tmp_db, sample_settings):
    await tmp_db.add_monitor(name="PS5", target_price_cents=None, required_keywords=["ps5"])
    bot = _bot()
    processor = OfferProcessor(sample_settings, tmp_db, bot)
    purchase = "https://bit.ly/comprar-ps5"
    for message_id, title, link in (
        (1, "Console PS5", f"Link do produto: {purchase}"),
        (2, "Controle PS5", ""),
        (3, "Carregador PS5", ""),
    ):
        await _post(tmp_db, message_id, f"{title}\nR$ 250\nhttps://t.me/ofertas\nhttps://chat.whatsapp.com/promos\n{link}")
    await processor.process_pending_inbox()
    await processor.process_pending_outbox()

    assert [
        [b.url for row in call.kwargs["reply_markup"].inline_keyboard for b in row if b.url]
        for call in bot.send_message.await_args_list
    ] == [
        [purchase, "https://t.me/c/1234567890/1"],
    ]


@pytest.mark.parametrize("error_type", [TelegramRetryAfter, TelegramNetworkError, TelegramServerError, TelegramBadRequest])
async def test_outbox_defers_only_transient_errors(tmp_db, sample_settings, monkeypatch, error_type):
    await tmp_db.add_monitor(name="PS5", target_price_cents=None, required_keywords=["ps5"])
    await _post(tmp_db, 1, "Console PS5\nR$ 2.500,00\nhttps://www.kabum.com.br/produto/123")
    method = SendMessage(chat_id=sample_settings.admin_telegram_user_id, text="PS5")
    error = (
        TelegramRetryAfter(method, "limite", retry_after=30)
        if error_type is TelegramRetryAfter else error_type(method, "erro")
    )
    bot = _bot()
    bot.send_message.side_effect = [error, SimpleNamespace(message_id=9999), SimpleNamespace(message_id=10000)]
    processor = OfferProcessor(sample_settings, tmp_db, bot)
    await processor.process_pending_inbox()
    if error_type is TelegramRetryAfter:
        item, = await tmp_db.fetch_pending_outbox()
        await tmp_db.enqueue_notification(item["offer_id"], item["chat_id"], "Segundo alerta")

    await processor.process_pending_outbox()
    assert await processor.process_pending_outbox() == 0
    bot.send_message.assert_awaited_once()
    monkeypatch.setattr("app.db.utc_now_iso", lambda: "9999-01-01T00:00:00+00:00")
    expected = {TelegramBadRequest: 0, TelegramRetryAfter: 2}.get(error_type, 1)
    assert await processor.process_pending_outbox() == expected
    assert bot.send_message.await_count == expected + 1
    assert await processor.process_pending_outbox() == 0


async def test_monitor_captures_only_active_sources(tmp_db, sample_settings):
    monitor = TelegramMonitor(sample_settings, tmp_db)
    event = SimpleNamespace(
        is_private=False, chat_id=CHAT_ID, get_chat=AsyncMock(return_value=SimpleNamespace(title="Promoções")),
        message=SimpleNamespace(message="Oferta", date=None, id=1, sender_id=None),
    )
    await monitor._process_event_message(event)
    assert await tmp_db.fetch_pending_inbox() == []
    await tmp_db.add_or_update_source(CHAT_ID, "Promoções")
    await monitor._process_event_message(event)
    await tmp_db.add_or_update_source(CHAT_ID, "Promoções", is_active=False)
    event.message.id = 2
    await monitor._process_event_message(event)
    assert [item["message_id"] for item in await tmp_db.fetch_pending_inbox()] == [1]


@pytest.mark.parametrize("interruption", [None, OSError("conexão perdida")])
async def test_monitor_recovers_from_disconnect(interruption):
    reconnected = asyncio.Event()
    keep_connected = asyncio.Event()
    stops = 0

    async def listen():
        if stops == 0:
            if interruption:
                raise interruption
            return
        reconnected.set()
        await keep_connected.wait()

    async def stop():
        nonlocal stops
        stops += 1

    monitor = SimpleNamespace(
        is_session_ready=lambda: True, start=AsyncMock(), run_until_disconnected=listen, stop=stop,
    )
    task = asyncio.create_task(_run_monitor(monitor, retry_delay=0))
    try:
        await asyncio.wait_for(reconnected.wait(), timeout=1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stops == 2
