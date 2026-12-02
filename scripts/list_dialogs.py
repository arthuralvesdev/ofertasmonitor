"""Script utilitário para inspecionar diálogos, canais e grupos da conta e exibir IDs para a allowlist."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from telethon import TelegramClient

from app.config import Settings


async def list_dialogs() -> None:
    try:
        settings = Settings.load()
    except Exception as e:
        print(f"Erro ao carregar configurações: {e}")
        sys.exit(1)

    session_base = str(settings.session_path)
    if session_base.endswith(".session"):
        session_base = session_base[:-8]

    client = TelegramClient(
        session=session_base,
        api_id=settings.telegram_api_id,
        api_hash=settings.telegram_api_hash,
    )

    await client.connect()
    if not await client.is_user_authorized():
        print("Conta não autenticada. Execute antes: python -m scripts.auth_telethon")
        await client.disconnect()
        return

    print("=" * 70)
    print("   CANAIS E GRUPOS DISPONÍVEIS NA CONTA")
    print("=" * 70)
    print(f"{'TIPO':<10} | {'CHAT ID':<16} | {'TÍTULO'}")
    print("-" * 70)

    count = 0
    async for dialog in client.iter_dialogs(limit=100):
        if dialog.is_channel or dialog.is_group:
            count += 1
            chat_type = "Canal" if dialog.is_channel else "Grupo"
            print(f"{chat_type:<10} | {dialog.id:<16} | {dialog.name}")

    print("-" * 70)
    print(f"Total encontrado: {count} canal(is)/grupo(s).")
    print("\nAdicione os IDs desejados no bot com: /addsource <chat_id> <Nome>")

    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(list_dialogs())
