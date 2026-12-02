"""Script interativo CLI para autenticação inicial da conta no Telegram via MTProto (Telethon)."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
from pathlib import Path

from telethon import TelegramClient

from app.config import Settings


async def authenticate() -> None:
    print("=" * 65)
    print("   OFERTASMONITOR - AUTENTICAÇÃO INICIAL TELEGRAM MTPROTO")
    print("=" * 65)

    try:
        settings = Settings.load()
    except Exception as e:
        print(f"Erro ao carregar configurações: {e}")
        print("Certifique-se de configurar TELEGRAM_API_ID e TELEGRAM_API_HASH no .env")
        sys.exit(1)

    session_path = settings.session_path
    session_path.parent.mkdir(parents=True, exist_ok=True)

    session_base = str(session_path)
    if session_base.endswith(".session"):
        session_base = session_base[:-8]

    print(f"Arquivo de sessão configurado em: {session_path}")
    print(f"API ID: {settings.telegram_api_id}")
    print("\nIniciando cliente para autenticação interativa...")

    client = TelegramClient(
        session=session_base,
        api_id=settings.telegram_api_id,
        api_hash=settings.telegram_api_hash,
    )

    await client.start()

    me = await client.get_me()
    print("\n" + "=" * 65)
    print("✅ AUTENTICAÇÃO CONCLUÍDA COM SUCESSO!")
    print("=" * 65)
    print(f"Nome da conta: {getattr(me, 'first_name', '')} {getattr(me, 'last_name', '') or ''}")
    print(f"Username: @{getattr(me, 'username', 'Sem username')}")
    print(f"ID do Usuário: {me.id}")
    print(f"Sessão gravada com sucesso em: {session_path}")

    # No Linux/POSIX, restringe permissão do arquivo de sessão para 0600 (somente leitura/escrita do proprietário)
    target_file = session_path if session_path.is_file() else Path(f"{session_path}.session")
    if target_file.is_file() and os.name == "posix":
        try:
            target_file.chmod(stat.S_IRUSR | stat.S_IWUSR)
            print("🔒 Permissões do arquivo de sessão ajustadas para 0600 (privadas).")
        except OSError:
            pass

    print("\n--- CANAIS E GRUPOS DISPONÍVEIS NA SUA CONTA ---")
    print("Copie os chat_id dos grupos de ofertas para usar no comando /addsource do bot:\n")

    count = 0
    async for dialog in client.iter_dialogs(limit=30):
        if dialog.is_channel or dialog.is_group:
            count += 1
            print(f"  📢 ID: {dialog.id:<15} | Título: {dialog.name}")

    if count == 0:
        print("  (Nenhum canal ou grupo recente listado)")

    print("\nAgora você pode iniciar o serviço do OfertasMonitor via Docker ou python -m app.main")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(authenticate())
