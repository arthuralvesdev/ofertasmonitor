"""Script de backup atômico e seguro do SQLite utilizando VACUUM INTO."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from app.config import Settings
from app.db import Database


async def run_backup(max_retained: int = 7) -> None:
    settings = Settings.load()
    db = Database(settings.database_path)

    if not settings.database_path.exists():
        print(f"Banco de dados não encontrado em {settings.database_path}. Nenhum backup realizado.")
        return

    backup_dir = settings.database_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_file = backup_dir / f"ofertas_backup_{timestamp}.db"

    print(f"Iniciando backup atômico do banco para: {backup_file}...")
    await db.vacuum_into_backup(backup_file)

    size_bytes = backup_file.stat().st_size
    print(f"✅ Backup concluído com sucesso! Tamanho: {size_bytes / 1024:.1f} KB")

    # Rotação de backups antigos (mantém os N mais recentes)
    existing_backups = sorted(
        backup_dir.glob("ofertas_backup_*.db"), key=lambda p: p.stat().st_mtime, reverse=True
    )

    if len(existing_backups) > max_retained:
        for old in existing_backups[max_retained:]:
            try:
                old.unlink()
                print(f"🗑️ Backup antigo removido: {old.name}")
            except OSError:
                pass


if __name__ == "__main__":
    asyncio.run(run_backup())
