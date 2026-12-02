"""Testes unitários para carregamento de configurações e segredos."""

import os
from pathlib import Path
import pytest

from app.config import Settings


def test_settings_load_from_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("TELEGRAM_API_ID", "123456")
    monkeypatch.setenv("TELEGRAM_API_HASH", "hashsecret123")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("ADMIN_TELEGRAM_USER_ID", "999888")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    settings = Settings.load()
    assert settings.telegram_api_id == 123456
    assert settings.telegram_api_hash == "hashsecret123"
    assert settings.telegram_bot_token == "123:ABC"
    assert settings.admin_telegram_user_id == 999888
    assert settings.deduplication_window_hours == 24


def test_settings_load_from_secret_file(monkeypatch, tmp_path: Path):
    secret_file = tmp_path / "bot_token_secret.txt"
    secret_file.write_text("secret_token_from_file\n", encoding="utf-8")

    monkeypatch.setenv("TELEGRAM_API_ID", "123456")
    monkeypatch.setenv("TELEGRAM_API_HASH", "hashsecret123")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN_FILE", str(secret_file))
    monkeypatch.setenv("ADMIN_TELEGRAM_USER_ID", "999888")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    settings = Settings.load()
    assert settings.telegram_bot_token == "secret_token_from_file"


def test_settings_missing_required_raises(monkeypatch):
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ADMIN_TELEGRAM_USER_ID", raising=False)

    with pytest.raises(ValueError, match="TELEGRAM_API_ID"):
        Settings.load()
