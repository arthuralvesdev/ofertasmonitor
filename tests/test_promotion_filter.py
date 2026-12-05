from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from app.processor import OfferProcessor


SOURCE = -1001234567890
PURCHASE = "https://s.shopee.com.br/exemplo"


async def _process(db, settings, message, *, source=SOURCE):
    await db.insert_inbox_message(
        chat_id=source, chat_title="Promoções", message_id=1, sender_id=None,
        raw_text=message, posted_at=datetime.now(timezone.utc).isoformat(),
    )
    await OfferProcessor(settings, db, MagicMock()).process_pending_inbox()
    return await db.fetch_pending_outbox()


@pytest.mark.parametrize("text", [
    "PS5 Baratinho",
    "meu ps5 de 2700 ta demorando a chegar",
    "Comprei meu PS5 por R$ 2.700 ontem. Foi aqui: " + PURCHASE,
    "Algum cupom de 1000 aí pro PS5?",
    "Console PS5 — vídeo comparativo por R$ 2.999\nhttps://youtu.be/comparativo",
    "Console PS5 R$ 2.999\nhttps://noticias.example/onde-comprar",
    "Console PS5\nR$ 2.999\nhttps://t.me/grupo_de_promos",
    "R$ 599\nLink PS5: " + PURCHASE,
    "Console PS5 R$ 20 OFF em R$ 99\n" + PURCHASE,
    "Headset Logitech G321 compatível com PC, PS4, PS5 e Switch\nR$ 297 PIX\n" + PURCHASE,
    "Controle DualSense para PlayStation 5 — R$ 299\n" + PURCHASE,
])
async def test_product_monitor_does_not_alert_for_conversation_news_or_compatibility(tmp_db, sample_settings, text):
    await tmp_db.add_monitor("PS5", None, ["ps5"])
    assert await _process(tmp_db, sample_settings, text) == []


async def test_product_with_coupon_and_discount_keeps_actual_price(tmp_db, sample_settings):
    await tmp_db.add_monitor("PS5", 400000, ["ps5"])
    await tmp_db.add_monitor("Cupom Shopee", None, ["shopee"], category="coupon")
    item, = await _process(tmp_db, sample_settings, (
        "🔥 Console PlayStation 5 Slim\nR$ 3.955,00\n"
        "Cupom: JOGUE10\n10% OFF em pedidos selecionados\n" + PURCHASE
    ))
    assert "OFERTA ENCONTRADA" in item["text"]
    assert "3.955,00" in item["text"]
    assert "JOGUE10" in item["text"]


async def test_targeted_accessory_can_match_compatibility_after_product_keyword(tmp_db, sample_settings):
    await tmp_db.add_monitor("PS5", None, ["ps5"])
    monitor = await tmp_db.add_monitor("Controle para PS5", None, ["controle", "ps5"])
    item, = await _process(tmp_db, sample_settings, "Controle DualSense para PS5 — R$ 299\n" + PURCHASE)
    assert (await tmp_db.get_offer(item["offer_id"])).monitor_id == monitor


@pytest.mark.parametrize(("source", "store", "expected"), [
    (SOURCE, "Shopee", True),
    (SOURCE - 1, "Shopee", False),
    (SOURCE, "", False),
])
async def test_standalone_coupon_respects_source_and_store_filters(tmp_db, sample_settings, source, store, expected):
    await tmp_db.add_monitor("PS5", None, ["ps5"])
    await tmp_db.add_monitor(
        "Cupons", None, ["todas"], category="coupon", allowed_sources=[SOURCE], allowed_stores=["Shopee"],
    )
    alerts = await _process(tmp_db, sample_settings, (
        f"Cupom {store} para PS5\nR$ 20 OFF nas compras acima de R$ 99\nCupom: JOGUE10"
    ), source=source)
    if expected:
        item, = alerts
        assert "CUPOM DISPONÍVEL" in item["text"]
        assert (await tmp_db.get_offer(item["offer_id"])).price_cents is None
    else:
        assert alerts == []
