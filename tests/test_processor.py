"""Testes de integração para o processador de ofertas e despachante de outbox."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.config import Settings
from app.db import Database
from app.processor import OfferProcessor


@pytest.mark.parametrize(
    ("chat_id", "source_url"),
    [
        (-1001234567890, "https://t.me/c/1234567890/42"),
        (-123456789, None),
    ],
)
@pytest.mark.asyncio
async def test_processor_inbox_to_outbox_flow(
    tmp_db: Database, sample_settings: Settings, chat_id: int, source_url: str | None
):
    # 1. Cria monitor para Ryzen 7 7800X3D
    await tmp_db.add_monitor(
        name="Ryzen 7 7800X3D",
        target_price_cents=230000,
        required_keywords=["7800x3d"],
    )

    # 2. Insere mensagem no inbox
    raw_promo = (
        "🔥 Ryzen 7 7800X3D\n"
        "R$ 2.199,00\n"
        "Kabum\n"
        "Cupom: PROMO100\n"
        "https://www.kabum.com.br/produto/12345"
    )
    await tmp_db.insert_inbox_message(
        chat_id=chat_id,
        chat_title="Promoções Hardware",
        message_id=42,
        sender_id=None,
        raw_text=raw_promo,
        posted_at="2026-09-02T12:00:00Z",
    )

    mock_bot = MagicMock()
    mock_sent_msg = MagicMock()
    mock_sent_msg.message_id = 9999
    mock_bot.send_message = AsyncMock(return_value=mock_sent_msg)

    processor = OfferProcessor(sample_settings, tmp_db, mock_bot)

    # 3. Processa inbox pendente
    processed_count = await processor.process_pending_inbox()
    assert processed_count == 1

    # Verifica se a oferta foi gravada
    offers = await tmp_db.get_recent_offers_for_monitor(1)
    assert len(offers) == 1
    offer = offers[0]
    assert offer.price_cents == 219900
    assert offer.store == "Kabum"
    assert offer.coupon == "PROMO100"

    # Verifica se há notificação pendente no outbox
    outbox_items = await tmp_db.fetch_pending_outbox()
    assert len(outbox_items) == 1
    assert "7800X3D" in outbox_items[0]["text"]
    assert "2.199,00" in outbox_items[0]["text"]

    # 4. Processa outbox pendente (disparo de notificação)
    sent_count = await processor.process_pending_outbox()
    assert sent_count == 1
    mock_bot.send_message.assert_called_once()
    keyboard = mock_bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard
    urls = [button.url for row in keyboard for button in row if button.url]
    assert urls == ["https://www.kabum.com.br/produto/12345"] + ([source_url] if source_url else [])

    # Verifica se o outbox foi marcado como enviado
    remaining_outbox = await tmp_db.fetch_pending_outbox()
    assert len(remaining_outbox) == 0


@pytest.mark.asyncio
async def test_coupon_alert_links_to_original_message(tmp_db: Database, sample_settings: Settings):
    await tmp_db.add_monitor(
        name="Cupom Kabum", target_price_cents=None, category="coupon", required_keywords=["kabum"]
    )
    redeem_url = "https://www.kabum.com.br/cupons"
    await tmp_db.insert_inbox_message(
        chat_id=-1001234567890,
        chat_title="Promoções",
        message_id=70,
        sender_id=None,
        raw_text=f"Kabum\nCupom: PROMO100\nResgate: {redeem_url}",
        posted_at=datetime.now(timezone.utc).isoformat(),
    )
    bot = MagicMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=9999))
    processor = OfferProcessor(sample_settings, tmp_db, bot)

    await processor.process_pending_inbox()
    await processor.process_pending_outbox()

    bot.send_message.assert_awaited_once()
    keyboard = bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard
    assert [button.url for row in keyboard for button in row if button.url] == [
        redeem_url,
        "https://t.me/c/1234567890/70",
    ]


@pytest.mark.asyncio
async def test_processor_ignores_unmatched_message(tmp_db: Database, sample_settings: Settings):
    await tmp_db.add_monitor(
        name="Ryzen 7 7800X3D",
        target_price_cents=230000,
        required_keywords=["7800x3d"],
    )

    # Mensagem sobre outro produto
    await tmp_db.insert_inbox_message(
        chat_id=-100123,
        chat_title="Promoções Hardware",
        message_id=43,
        sender_id=None,
        raw_text="Mouse Gamer RGB R$ 99 na Amazon",
        posted_at="2026-09-02T12:05:00Z",
    )

    mock_bot = MagicMock()
    processor = OfferProcessor(sample_settings, tmp_db, mock_bot)
    await processor.process_pending_inbox()

    # Nenhuma oferta gerada
    offers = await tmp_db.get_recent_offers_for_monitor(1)
    assert len(offers) == 0
    assert len(await tmp_db.fetch_pending_outbox()) == 0


@pytest.mark.asyncio
async def test_product_alert_uses_ad_title_and_notifies_once(tmp_db: Database, sample_settings: Settings):
    for name in ("ps5", "playstation 5"):
        await tmp_db.add_monitor(name=name, target_price_cents=None, required_keywords=["ps5"])

    bot = MagicMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=9999))
    processor = OfferProcessor(sample_settings, tmp_db, bot)
    posted_at = datetime.now(timezone.utc).isoformat()
    controller = "Controle Sem Fio Sony DualSense Hyperpop, PS5, Remix Green, Verde - 1000048534"
    console = "Console Sony PlayStation 5 Slim 1 TB"
    for message_id, raw_text, expected_title, expected_price, expected_header in (
        (
            1,
            f"🔥 {controller}\n\n💰 R$ 330\n📝 Cupom: DESCONTO\nhttps://shopee.com.br/controle",
            controller, "330,00", "OFERTA ENCONTRADA",
        ),
        (
            2, f"{controller} - R$ 300\nhttps://shopee.com.br/controle",
            controller, "300,00", "QUEDA DE PREÇO",
        ),
        (
            3, f"🔥 OFERTA DO DIA\n🎮 {console}\n💵 R$ 3.299,00\nhttps://shopee.com.br/console",
            console, "3.299,00", "OFERTA ENCONTRADA",
        ),
        (
            4, "R$ 599\nLink PS5: https://shopee.com.br/sem-titulo",
            "Não identificado no anúncio", "599,00", "OFERTA ENCONTRADA",
        ),
    ):
        before = len(await tmp_db.fetch_pending_outbox())
        await tmp_db.insert_inbox_message(
            chat_id=-(1001234567890 + message_id),
            chat_title="Promoções",
            message_id=message_id,
            sender_id=None,
            raw_text=raw_text,
            posted_at=posted_at,
        )
        await processor.process_pending_inbox()
        outbox = await tmp_db.fetch_pending_outbox()
        assert f"Produto:</b> {expected_title}\n" in outbox[before]["text"]
        assert len(outbox) == before + 1
        assert expected_price in outbox[-1]["text"]
        assert expected_header in outbox[-1]["text"]
        assert (await tmp_db.get_offer(outbox[-1]["offer_id"])).title == expected_title

    await processor.process_pending_outbox()
    price_drop = bot.send_message.await_args_list[1].kwargs
    assert "QUEDA DE PREÇO" in price_drop["text"]
    assert "https://t.me/c/1234567892/2" in {
        button.url for row in price_drop["reply_markup"].inline_keyboard for button in row
    }
