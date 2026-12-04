"""Testes unitários para persistência no SQLite e operações do banco."""

from pathlib import Path
import pytest
import aiosqlite

from app.db import Database


@pytest.mark.asyncio
async def test_monitor_crud(tmp_db: Database):
    m_id = await tmp_db.add_monitor(
        name="RTX 5070",
        target_price_cents=450000,
        required_keywords=["5070"],
        excluded_keywords=["ti", "super"],
    )
    assert m_id > 0

    monitors = await tmp_db.list_monitors()
    assert len(monitors) == 1
    m = monitors[0]
    assert m.name == "RTX 5070"
    assert m.target_price_cents == 450000
    assert "5070" in m.required_keywords
    assert "ti" in m.excluded_keywords

    # Atualiza filtros
    updated = await tmp_db.update_monitor_filters(m_id, excluded_keywords=["ti", "usada"])
    assert updated is True
    m_reloaded = await tmp_db.get_monitor(m_id)
    assert m_reloaded is not None
    assert "usada" in m_reloaded.excluded_keywords

    # Pausa e reativa
    await tmp_db.set_monitor_active(m_id, False)
    active_list = await tmp_db.list_monitors(only_active=True)
    assert len(active_list) == 0

    # Deleta
    deleted = await tmp_db.delete_monitor(m_id)
    assert deleted is True
    assert await tmp_db.get_monitor(m_id) is None


@pytest.mark.asyncio
async def test_sources_allowlist(tmp_db: Database):
    await tmp_db.add_or_update_source(-100111, "Canal Promo 1", is_active=True)
    await tmp_db.add_or_update_source(-100222, "Canal Promo 2", is_active=False)

    assert await tmp_db.is_source_active(-100111)
    assert not await tmp_db.is_source_active(-100222)

    sources = await tmp_db.list_sources()
    assert len(sources) == 2


@pytest.mark.asyncio
async def test_inbox_idempotency(tmp_db: Database):
    # Primeira inserção: sucesso
    res1 = await tmp_db.insert_inbox_message(
        chat_id=-1001,
        chat_title="Grupo Teste",
        message_id=500,
        sender_id=123,
        raw_text="Mensagem promocional",
        posted_at="2026-09-02T12:00:00Z",
    )
    assert res1 is True

    # Segunda inserção da mesma mensagem: ignorada (idempotente)
    res2 = await tmp_db.insert_inbox_message(
        chat_id=-1001,
        chat_title="Grupo Teste",
        message_id=500,
        sender_id=123,
        raw_text="Mensagem repetida",
        posted_at="2026-09-02T12:00:00Z",
    )
    assert res2 is False

    pending = await tmp_db.fetch_pending_inbox()
    assert len(pending) == 1
    await tmp_db.mark_inbox_status(pending[0]["id"], "processed")
    assert len(await tmp_db.fetch_pending_inbox()) == 0


@pytest.mark.asyncio
async def test_offer_stats_and_sightings(tmp_db: Database):
    m_id = await tmp_db.add_monitor("Air Fryer", 35000, ["airfryer"])

    # Primeira oferta: R$ 300 (30000 centavos)
    offer_id = await tmp_db.insert_offer(
        monitor_id=m_id,
        price_cents=30000,
        normal_price_cents=40000,
        store="Amazon",
        coupon=None,
        original_url="https://amzn.to/airfryer",
        canonical_url="https://amzn.to/airfryer",
        deal_fingerprint="fp1",
        title="Air Fryer",
        raw_message_id=1,
        raw_chat_id=-1001,
        raw_chat_title="Grupo A",
        seen_at="2026-09-02T10:00:00Z",
    )
    assert (await tmp_db.get_offer(offer_id)).sightings_count == 0
    await tmp_db.register_offer_sighting(
        offer_id=offer_id,
        chat_id=-1001,
        chat_title="Grupo A",
        message_id=1,
        price_cents=30000,
        seen_at="2026-09-02T10:00:00Z",
        raw_text="primeira publicação",
    )

    # Adiciona repetições da oferta em outros grupos
    await tmp_db.register_offer_sighting(
        offer_id=offer_id,
        chat_id=-1002,
        chat_title="Grupo B",
        message_id=2,
        price_cents=30000,
        seen_at="2026-09-02T10:05:00Z",
        raw_text="repost",
    )
    await tmp_db.register_offer_sighting(
        offer_id=offer_id,
        chat_id=-1002,
        chat_title="Grupo B",
        message_id=3,
        price_cents=30000,
        seen_at="2026-09-02T10:10:00Z",
        raw_text="repost 2",
    )

    offer = await tmp_db.get_offer(offer_id)
    assert offer is not None
    # 1 inicial + 2 novas ocorrências = 3
    assert offer.sightings_count == 3

    async with tmp_db.connect() as conn:
        await conn.execute("UPDATE offers SET sightings_count = 4 WHERE id = ?", (offer_id,))
        await conn.execute("ALTER TABLE notification_outbox DROP COLUMN retry_at")
        await conn.commit()
    await tmp_db.init_db()
    assert (await tmp_db.get_offer(offer_id)).sightings_count == 3
    await tmp_db.enqueue_notification(offer_id, 123, "alerta")
    assert len(await tmp_db.fetch_pending_outbox()) == 1

    # Estatísticas do monitor
    stats = await tmp_db.get_monitor_stats(m_id)
    assert stats["min_price_cents"] == 30000
    assert stats["avg_price_cents"] == 30000
    assert stats["total_offers"] == 1
    # Grupo B tem 2 sightings
    top_sources = stats["top_sources"]
    assert len(top_sources) >= 1
    assert top_sources[0]["chat_title"] == "Grupo B"
    assert top_sources[0]["sightings"] == 2


@pytest.mark.asyncio
async def test_vacuum_backup(tmp_db: Database, tmp_path: Path):
    backup_file = tmp_path / "backup_dest.db"
    await tmp_db.vacuum_into_backup(backup_file)

    assert backup_file.is_file()
    assert backup_file.stat().st_size > 0

    # Valida que o backup é um banco SQLite íntegro abrindo-o
    async with aiosqlite.connect(str(backup_file)) as conn:
        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
            tables = [r[0] for r in await cur.fetchall()]
            assert "monitors" in tables
            assert "offers" in tables
