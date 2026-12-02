"""Monitor de canais e grupos do Telegram usando Telethon e MTProto sob a conta do usuário."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from telethon import TelegramClient, events
from telethon.tl.custom import Message as TelethonMessage

from app.config import Settings
from app.db import Database

logger = logging.getLogger(__name__)


class TelegramMonitor:
    """Gerencia a conexão MTProto com a conta pessoal do Telegram e escuta novas mensagens."""

    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.client: Optional[TelegramClient] = None
        self._running = False

    def is_session_ready(self) -> bool:
        """Verifica se o arquivo de sessão existe para permitir inicialização não interativa."""
        # Se session_path for um arquivo SQLite, o Telethon pode criar com extensão .session
        path = self.settings.session_path
        if path.is_file():
            return True
        session_file = Path(f"{path}.session")
        return session_file.is_file()

    async def start(self) -> None:
        """Inicializa o cliente Telethon e registra os ouvintes de eventos."""
        session_base = str(self.settings.session_path)
        if session_base.endswith(".session"):
            session_base = session_base[:-8]

        logger.info("Iniciando cliente Telethon com sessão em: %s", self.settings.session_path)

        self.client = TelegramClient(
            session=session_base,
            api_id=self.settings.telegram_api_id,
            api_hash=self.settings.telegram_api_hash,
        )

        @self.client.on(events.NewMessage)
        async def handle_new_message(event: events.NewMessage.Event) -> None:
            await self._process_event_message(event)

        await self.client.connect()

        if not await self.client.is_user_authorized():
            logger.error(
                "Sessão do Telegram não autorizada! "
                "Execute primeiro o script interativo de autenticação: "
                "python -m scripts.auth_telethon"
            )
            await self.client.disconnect()
            raise RuntimeError("Sessão do Telethon não autorizada. Execute o script de login inicial.")

        me = await self.client.get_me()
        user_name = getattr(me, "first_name", "") or getattr(me, "username", "Usuário")
        logger.info("Telethon conectado com sucesso como: %s (ID: %s)", user_name, me.id)
        self._running = True

    async def _process_event_message(self, event: events.NewMessage.Event) -> None:
        """Filtra e enfileira novas mensagens recebidas no inbox do banco de dados."""
        # 1. Ignora conversas privadas (DMs) para garantir total privacidade do usuário
        if event.is_private:
            return

        message: TelethonMessage = event.message
        raw_text = (message.message or "").strip()
        if not raw_text:
            return

        chat_id = event.chat_id
        if not chat_id:
            return

        # 2. Verifica se o chat está na allowlist cadastrada no banco
        active_sources = await self.db.get_active_source_ids()
        if active_sources and chat_id not in active_sources:
            return

        # 3. Obtém título amigável do chat
        chat_title = None
        try:
            chat = await event.get_chat()
            chat_title = getattr(chat, "title", None) or getattr(chat, "username", None)
        except Exception:
            pass

        posted_at = (
            message.date.isoformat()
            if message.date
            else datetime.now(timezone.utc).isoformat()
        )

        # 4. Insere no inbox persistente com chave única idempotente
        inserted = await self.db.insert_inbox_message(
            chat_id=chat_id,
            chat_title=chat_title,
            message_id=message.id,
            sender_id=message.sender_id,
            raw_text=raw_text,
            posted_at=posted_at,
        )

        if inserted:
            logger.debug(
                "Nova mensagem salva no inbox: Chat '%s' (%s) | Msg ID %s",
                chat_title or chat_id,
                chat_id,
                message.id,
            )

    async def run_until_disconnected(self) -> None:
        """Mantém o cliente Telethon em execução até sinal de parada."""
        if self.client:
            await self.client.run_until_disconnected()

    async def stop(self) -> None:
        """Desconecta o cliente Telethon de forma limpa."""
        self._running = False
        if self.client and self.client.is_connected():
            logger.info("Desconectando cliente Telethon...")
            await self.client.disconnect()
            logger.info("Telethon desconectado.")
