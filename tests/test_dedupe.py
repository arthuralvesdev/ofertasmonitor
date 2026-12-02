"""Testes unitários para motor de deduplicação e fingerprints."""

from datetime import datetime, timezone

import pytest

from app.db import Database
from app.dedupe import DeduplicationAction, evaluate_deduplication, generate_deal_fingerprint


def test_generate_deal_fingerprint_stability():
    fp1 = generate_deal_fingerprint(
        monitor_id=1,
        canonical_url="https://kabum.com.br/produto/123",
        normalized_title="Ryzen 7 7800X3D",
        price_cents=219900,
        coupon="PROMO100",
        store="Kabum",
    )
    fp2 = generate_deal_fingerprint(
        monitor_id=1,
        canonical_url="https://kabum.com.br/produto/123",
        normalized_title="Ryzen 7 7800X3D",
        price_cents=219900,
        coupon="PROMO100",
        store="Kabum",
    )
    assert fp1 == fp2
    assert len(fp1) == 32


@pytest.mark.asyncio
async def test_evaluate_deduplication_lifecycle(tmp_db: Database):
    # 1. Cria monitor base
    m_id = await tmp_db.add_monitor(
        name="Ryzen 7 7800X3D",
        target_price_cents=250000,
        required_keywords=["7800x3d"],
    )

    url = "https://kabum.com.br/produto/123"
    fp = generate_deal_fingerprint(m_id, url, "Ryzen 7 7800X3D", 220000, "PROMO", "Kabum")

    # Primeira ocorrência: deve ser NEW_OFFER
    action1, existing1 = await evaluate_deduplication(
        db=tmp_db,
        monitor_id=m_id,
        deal_fingerprint=fp,
        canonical_url=url,
        price_cents=220000,
        window_hours=24,
    )
    assert action1 == DeduplicationAction.NEW_OFFER
    assert existing1 is None

    # Insere a primeira oferta no banco
    offer_id = await tmp_db.insert_offer(
        monitor_id=m_id,
        price_cents=220000,
        normal_price_cents=250000,
        store="Kabum",
        coupon="PROMO",
        original_url=url,
        canonical_url=url,
        deal_fingerprint=fp,
        title="Ryzen 7 7800X3D",
        raw_message_id=101,
        raw_chat_id=-1001,
        raw_chat_title="Grupo 1",
        seen_at=datetime.now(timezone.utc).isoformat(),
    )

    # Segunda ocorrência idêntica em outro grupo: deve ser DUPLICATE_IGNORE
    action2, existing2 = await evaluate_deduplication(
        db=tmp_db,
        monitor_id=m_id,
        deal_fingerprint=fp,
        canonical_url=url,
        price_cents=220000,
        window_hours=24,
    )
    assert action2 == DeduplicationAction.DUPLICATE_IGNORE
    assert existing2 is not None
    assert existing2.id == offer_id

    # Terceira ocorrência com queda de preço (R$ 1.999): deve ser PRICE_DROP_NOTIFY
    action3, existing3 = await evaluate_deduplication(
        db=tmp_db,
        monitor_id=m_id,
        deal_fingerprint=fp,
        canonical_url=url,
        price_cents=199900,
        window_hours=24,
    )
    assert action3 == DeduplicationAction.PRICE_DROP_NOTIFY
    assert existing3 is not None
    assert existing3.id == offer_id
