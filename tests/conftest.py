"""Fixtures e utilitários de teste para o OfertasMonitor."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import AsyncIterator

import pytest
import pytest_asyncio

from app.config import Settings
from app.db import Database


@pytest.fixture
def sample_settings(tmp_path: Path) -> Settings:
    """Retorna instância de configurações seguras apontando para diretório temporário."""
    return Settings(
        telegram_api_id=123456,
        telegram_api_hash="abcdef0123456789abcdef0123456789",
        telegram_bot_token="123456789:ABCDefGhIJKlmNoPQRsTUVwxyZ_1234567",
        admin_telegram_user_id=987654321,
        database_path=tmp_path / "test_ofertas.db",
        session_path=tmp_path / "test_telethon.session",
        deduplication_window_hours=24,
        log_level="DEBUG",
        timezone="America/Sao_Paulo",
    )


@pytest_asyncio.fixture
async def tmp_db(tmp_path: Path) -> AsyncIterator[Database]:
    """Cria banco de dados temporário com schema aplicado para cada teste."""
    db_file = tmp_path / "test_run.db"
    database = Database(db_file)
    await database.init_db()
    yield database
