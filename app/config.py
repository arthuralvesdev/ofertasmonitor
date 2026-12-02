"""Gerenciador de configurações e segredos do OfertasMonitor."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _read_secret_file(path_str: str) -> Optional[str]:
    """Lê o conteúdo de um arquivo de segredo, removendo espaços e quebras de linha."""
    path = Path(path_str)
    if path.is_file():
        try:
            content = path.read_text(encoding="utf-8").strip()
            return content if content else None
        except OSError:
            return None
    return None


def _get_secret_or_env(name: str, default: Optional[str] = None) -> Optional[str]:
    """
    Busca um valor seguindo a precedência:
    1. Variável com sufixo _FILE (ex: TELEGRAM_BOT_TOKEN_FILE=/run/secrets/bot_token)
    2. Arquivo padrão em /run/secrets/<name_lower>
    3. Variável de ambiente direta (ex: TELEGRAM_BOT_TOKEN)
    4. Valor padrão (default)
    """
    file_env_key = f"{name}_FILE"
    file_env_val = os.getenv(file_env_key)
    if file_env_val:
        secret_content = _read_secret_file(file_env_val)
        if secret_content is not None:
            return secret_content

    docker_secret_path = Path("/run/secrets") / name.lower()
    if docker_secret_path.is_file():
        secret_content = _read_secret_file(str(docker_secret_path))
        if secret_content is not None:
            return secret_content

    direct_val = os.getenv(name)
    if direct_val is not None and direct_val.strip() != "":
        return direct_val.strip()

    return default


def _load_env_file_if_present(env_path: Optional[Path] = None) -> None:
    """Lê um arquivo .env simples sem exigir bibliotecas externas pesadas."""
    target = env_path or Path(".env")
    if not target.is_file():
        return

    try:
        lines = target.read_text(encoding="utf-8").splitlines()
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


@dataclass(frozen=True)
class Settings:
    """Configurações da aplicação."""

    telegram_api_id: int
    telegram_api_hash: str
    telegram_bot_token: str
    admin_telegram_user_id: int
    database_path: Path
    session_path: Path
    deduplication_window_hours: int = 24
    log_level: str = "INFO"
    timezone: str = "America/Sao_Paulo"

    @classmethod
    def load(cls, env_file: Optional[Path] = None) -> Settings:
        """Carrega e valida as configurações do ambiente e segredos."""
        _load_env_file_if_present(env_file)

        raw_api_id = _get_secret_or_env("TELEGRAM_API_ID")
        if not raw_api_id:
            raise ValueError("TELEGRAM_API_ID não configurado.")
        try:
            api_id = int(raw_api_id)
        except ValueError as err:
            raise ValueError(f"TELEGRAM_API_ID inválido (esperado número inteiro): {raw_api_id}") from err

        api_hash = _get_secret_or_env("TELEGRAM_API_HASH")
        if not api_hash:
            raise ValueError("TELEGRAM_API_HASH não configurado.")

        bot_token = _get_secret_or_env("TELEGRAM_BOT_TOKEN")
        if not bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN não configurado.")

        raw_admin_id = _get_secret_or_env("ADMIN_TELEGRAM_USER_ID")
        if not raw_admin_id:
            raise ValueError("ADMIN_TELEGRAM_USER_ID não configurado.")
        try:
            admin_id = int(raw_admin_id)
        except ValueError as err:
            raise ValueError(
                f"ADMIN_TELEGRAM_USER_ID inválido (esperado número inteiro): {raw_admin_id}"
            ) from err

        data_dir = Path(os.getenv("DATA_DIR", "./data"))
        db_path_str = _get_secret_or_env("DATABASE_PATH", str(data_dir / "ofertas.db"))
        session_path_str = _get_secret_or_env(
            "TELEGRAM_SESSION_PATH", str(data_dir / "telethon_user.session")
        )

        db_path = Path(db_path_str)
        session_path = Path(session_path_str)

        raw_dedupe_hours = _get_secret_or_env("DEDUPLICATION_WINDOW_HOURS", "24")
        try:
            dedupe_hours = int(raw_dedupe_hours or "24")
        except ValueError:
            dedupe_hours = 24

        log_level = (_get_secret_or_env("LOG_LEVEL", "INFO") or "INFO").upper()
        timezone = _get_secret_or_env("TIMEZONE", "America/Sao_Paulo") or "America/Sao_Paulo"

        return cls(
            telegram_api_id=api_id,
            telegram_api_hash=api_hash,
            telegram_bot_token=bot_token,
            admin_telegram_user_id=admin_id,
            database_path=db_path,
            session_path=session_path,
            deduplication_window_hours=dedupe_hours,
            log_level=log_level,
            timezone=timezone,
        )
