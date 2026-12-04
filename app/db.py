"""Gerenciamento do banco de dados SQLite com aiosqlite, WAL e operações assíncronas."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import aiosqlite


def utc_now_iso() -> str:
    """Retorna timestamp UTC em formato ISO-8601 legível."""
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    target_price_cents INTEGER,
    required_keywords TEXT NOT NULL,
    excluded_keywords TEXT NOT NULL DEFAULT '[]',
    allowed_stores TEXT NOT NULL DEFAULT '[]',
    allowed_sources TEXT NOT NULL DEFAULT '[]',
    category TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    chat_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    username TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inbox_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    chat_title TEXT,
    message_id INTEGER NOT NULL,
    sender_id INTEGER,
    raw_text TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(chat_id, message_id)
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    price_cents INTEGER,
    normal_price_cents INTEGER,
    store TEXT,
    coupon TEXT,
    original_url TEXT,
    canonical_url TEXT,
    deal_fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    raw_message_id INTEGER NOT NULL,
    raw_chat_id INTEGER NOT NULL,
    raw_chat_title TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    sightings_count INTEGER NOT NULL DEFAULT 0,
    notification_status TEXT NOT NULL DEFAULT 'pending',
    ignored_by_user INTEGER NOT NULL DEFAULT 0,
    notification_message_id INTEGER
);

CREATE TABLE IF NOT EXISTS offer_sightings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL,
    chat_title TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    price_cents INTEGER,
    seen_at TEXT NOT NULL,
    raw_text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    buttons_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    retry_at TEXT,
    sent_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_inbox_pending ON inbox_messages(status, id);
CREATE INDEX IF NOT EXISTS idx_offers_fingerprint ON offers(monitor_id, deal_fingerprint, first_seen_at);
CREATE INDEX IF NOT EXISTS idx_offers_canonical_url ON offers(canonical_url);
CREATE INDEX IF NOT EXISTS idx_outbox_pending ON notification_outbox(status, id);
CREATE INDEX IF NOT EXISTS idx_sightings_offer ON offer_sightings(offer_id);
CREATE INDEX IF NOT EXISTS idx_monitors_active ON monitors(is_active);
CREATE INDEX IF NOT EXISTS idx_sources_active ON sources(is_active);
"""


@dataclass
class MonitorRecord:
    id: int
    name: str
    target_price_cents: Optional[int]
    required_keywords: List[str]
    excluded_keywords: List[str]
    allowed_stores: List[str]
    allowed_sources: List[int]
    category: Optional[str]
    is_active: bool
    created_at: str
    updated_at: str


@dataclass
class OfferRecord:
    id: int
    monitor_id: int
    price_cents: Optional[int]
    normal_price_cents: Optional[int]
    store: Optional[str]
    coupon: Optional[str]
    original_url: Optional[str]
    canonical_url: Optional[str]
    deal_fingerprint: str
    title: str
    raw_message_id: int
    raw_chat_id: int
    raw_chat_title: Optional[str]
    first_seen_at: str
    last_seen_at: str
    sightings_count: int
    notification_status: str
    ignored_by_user: bool
    notification_message_id: Optional[int]


class Database:
    """Encapsula operações assíncronas com SQLite."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._ensure_parent_dir()

    def _ensure_parent_dir(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Abre conexão configurando pragmas recomendados."""
        conn = await aiosqlite.connect(str(self.db_path))
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode = WAL;")
        await conn.execute("PRAGMA synchronous = NORMAL;")
        await conn.execute("PRAGMA busy_timeout = 5000;")
        await conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
        finally:
            await conn.close()

    async def init_db(self) -> None:
        """Aplica o schema inicial."""
        async with self.connect() as conn:
            await conn.executescript(SCHEMA_SQL)
            async with conn.execute("PRAGMA table_info(notification_outbox)") as cur:
                columns = {row["name"] for row in await cur.fetchall()}
            if "retry_at" not in columns:
                await conn.execute("ALTER TABLE notification_outbox ADD COLUMN retry_at TEXT")
            await conn.execute(
                """
                UPDATE offers
                SET sightings_count = (SELECT COUNT(*) FROM offer_sightings s WHERE s.offer_id = offers.id)
                WHERE sightings_count != (SELECT COUNT(*) FROM offer_sightings s WHERE s.offer_id = offers.id)
                """
            )
            await conn.commit()

    # --- MONITORS ---

    async def add_monitor(
        self,
        name: str,
        target_price_cents: Optional[int],
        required_keywords: List[str],
        excluded_keywords: Optional[List[str]] = None,
        allowed_stores: Optional[List[str]] = None,
        allowed_sources: Optional[List[int]] = None,
        category: Optional[str] = None,
    ) -> int:
        now = utc_now_iso()
        req_json = json.dumps(required_keywords, ensure_ascii=False)
        exc_json = json.dumps(excluded_keywords or [], ensure_ascii=False)
        stores_json = json.dumps(allowed_stores or [], ensure_ascii=False)
        sources_json = json.dumps(allowed_sources or [], ensure_ascii=False)

        async with self.connect() as conn:
            cur = await conn.execute(
                """
                INSERT INTO monitors (
                    name, target_price_cents, required_keywords, excluded_keywords,
                    allowed_stores, allowed_sources, category, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    name.strip(),
                    target_price_cents,
                    req_json,
                    exc_json,
                    stores_json,
                    sources_json,
                    category,
                    now,
                    now,
                ),
            )
            await conn.commit()
            return cur.lastrowid  # type: ignore

    async def list_monitors(self, only_active: bool = False) -> List[MonitorRecord]:
        query = "SELECT * FROM monitors"
        if only_active:
            query += " WHERE is_active = 1"
        query += " ORDER BY id ASC"

        async with self.connect() as conn:
            async with conn.execute(query) as cur:
                rows = await cur.fetchall()

        monitors = []
        for r in rows:
            monitors.append(
                MonitorRecord(
                    id=r["id"],
                    name=r["name"],
                    target_price_cents=r["target_price_cents"],
                    required_keywords=json.loads(r["required_keywords"]),
                    excluded_keywords=json.loads(r["excluded_keywords"]),
                    allowed_stores=json.loads(r["allowed_stores"]),
                    allowed_sources=json.loads(r["allowed_sources"]),
                    category=r["category"],
                    is_active=bool(r["is_active"]),
                    created_at=r["created_at"],
                    updated_at=r["updated_at"],
                )
            )
        return monitors

    async def get_monitor(self, monitor_id: int) -> Optional[MonitorRecord]:
        async with self.connect() as conn:
            async with conn.execute("SELECT * FROM monitors WHERE id = ?", (monitor_id,)) as cur:
                r = await cur.fetchone()
                if not r:
                    return None
                return MonitorRecord(
                    id=r["id"],
                    name=r["name"],
                    target_price_cents=r["target_price_cents"],
                    required_keywords=json.loads(r["required_keywords"]),
                    excluded_keywords=json.loads(r["excluded_keywords"]),
                    allowed_stores=json.loads(r["allowed_stores"]),
                    allowed_sources=json.loads(r["allowed_sources"]),
                    category=r["category"],
                    is_active=bool(r["is_active"]),
                    created_at=r["created_at"],
                    updated_at=r["updated_at"],
                )

    async def delete_monitor(self, monitor_id: int) -> bool:
        async with self.connect() as conn:
            cur = await conn.execute("DELETE FROM monitors WHERE id = ?", (monitor_id,))
            await conn.commit()
            return cur.rowcount > 0

    async def set_monitor_active(self, monitor_id: int, is_active: bool) -> bool:
        now = utc_now_iso()
        async with self.connect() as conn:
            cur = await conn.execute(
                "UPDATE monitors SET is_active = ?, updated_at = ? WHERE id = ?",
                (1 if is_active else 0, now, monitor_id),
            )
            await conn.commit()
            return cur.rowcount > 0

    async def update_monitor_filters(
        self,
        monitor_id: int,
        required_keywords: Optional[List[str]] = None,
        excluded_keywords: Optional[List[str]] = None,
        target_price_cents: Optional[int] = None,
        clear_target_price: bool = False,
    ) -> bool:
        fields = ["updated_at = ?"]
        values: List[Any] = [utc_now_iso()]

        if required_keywords is not None:
            fields.append("required_keywords = ?")
            values.append(json.dumps(required_keywords, ensure_ascii=False))

        if excluded_keywords is not None:
            fields.append("excluded_keywords = ?")
            values.append(json.dumps(excluded_keywords, ensure_ascii=False))

        if clear_target_price:
            fields.append("target_price_cents = NULL")
        elif target_price_cents is not None:
            fields.append("target_price_cents = ?")
            values.append(target_price_cents)
        values.append(monitor_id)
        sql = f"UPDATE monitors SET {', '.join(fields)} WHERE id = ?"

        async with self.connect() as conn:
            cur = await conn.execute(sql, values)
            await conn.commit()
            return cur.rowcount > 0

    # --- SOURCES ---

    async def add_or_update_source(
        self, chat_id: int, title: str, username: Optional[str] = None, is_active: bool = True
    ) -> None:
        now = utc_now_iso()
        async with self.connect() as conn:
            await conn.execute(
                """
                INSERT INTO sources (chat_id, title, username, is_active, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    username = excluded.username,
                    is_active = excluded.is_active
                """,
                (chat_id, title, username, 1 if is_active else 0, now),
            )
            await conn.commit()

    async def is_source_active(self, chat_id: int) -> bool:
        async with self.connect() as conn:
            async with conn.execute(
                "SELECT 1 FROM sources WHERE chat_id = ? AND is_active = 1", (chat_id,)
            ) as cur:
                return await cur.fetchone() is not None

    async def list_sources(self) -> List[Dict[str, Any]]:
        async with self.connect() as conn:
            async with conn.execute("SELECT * FROM sources ORDER BY title ASC") as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]

    # --- INBOX ---

    async def insert_inbox_message(
        self,
        chat_id: int,
        chat_title: Optional[str],
        message_id: int,
        sender_id: Optional[int],
        raw_text: str,
        posted_at: str,
    ) -> bool:
        """Insere mensagem recebida no inbox com chave idempotente UNIQUE(chat_id, message_id)."""
        now = utc_now_iso()
        async with self.connect() as conn:
            try:
                await conn.execute(
                    """
                    INSERT INTO inbox_messages (
                        chat_id, chat_title, message_id, sender_id, raw_text, posted_at, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (chat_id, chat_title, message_id, sender_id, raw_text, posted_at, now),
                )
                await conn.commit()
                return True
            except aiosqlite.IntegrityError:
                # Já recebido
                return False

    async def fetch_pending_inbox(self, limit: int = 50) -> List[Dict[str, Any]]:
        async with self.connect() as conn:
            async with conn.execute(
                "SELECT * FROM inbox_messages WHERE status = 'pending' ORDER BY id ASC LIMIT ?",
                (limit,),
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]

    async def mark_inbox_status(
        self, inbox_id: int, status: str, error_message: Optional[str] = None
    ) -> None:
        async with self.connect() as conn:
            await conn.execute(
                "UPDATE inbox_messages SET status = ?, error_message = ? WHERE id = ?",
                (status, error_message, inbox_id),
            )
            await conn.commit()

    # --- OFFERS & DEDUPLICATION ---

    async def find_recent_offer_by_fingerprint(
        self, monitor_id: int, deal_fingerprint: str, since_iso: str
    ) -> Optional[OfferRecord]:
        async with self.connect() as conn:
            async with conn.execute(
                """
                SELECT * FROM offers
                WHERE monitor_id = ? AND deal_fingerprint = ? AND last_seen_at >= ?
                ORDER BY last_seen_at DESC LIMIT 1
                """,
                (monitor_id, deal_fingerprint, since_iso),
            ) as cur:
                r = await cur.fetchone()
                if not r:
                    return None
                return self._row_to_offer(r)

    async def find_recent_offer_by_canonical_url(
        self, monitor_id: int, canonical_url: str, since_iso: str
    ) -> Optional[OfferRecord]:
        async with self.connect() as conn:
            async with conn.execute(
                """
                SELECT * FROM offers
                WHERE monitor_id = ? AND canonical_url = ? AND last_seen_at >= ?
                ORDER BY last_seen_at DESC LIMIT 1
                """,
                (monitor_id, canonical_url, since_iso),
            ) as cur:
                r = await cur.fetchone()
                if not r:
                    return None
                return self._row_to_offer(r)

    @staticmethod
    def _row_to_offer(r: aiosqlite.Row) -> OfferRecord:
        return OfferRecord(
            id=r["id"],
            monitor_id=r["monitor_id"],
            price_cents=r["price_cents"],
            normal_price_cents=r["normal_price_cents"],
            store=r["store"],
            coupon=r["coupon"],
            original_url=r["original_url"],
            canonical_url=r["canonical_url"],
            deal_fingerprint=r["deal_fingerprint"],
            title=r["title"],
            raw_message_id=r["raw_message_id"],
            raw_chat_id=r["raw_chat_id"],
            raw_chat_title=r["raw_chat_title"],
            first_seen_at=r["first_seen_at"],
            last_seen_at=r["last_seen_at"],
            sightings_count=r["sightings_count"],
            notification_status=r["notification_status"],
            ignored_by_user=bool(r["ignored_by_user"]),
            notification_message_id=r["notification_message_id"],
        )

    async def insert_offer(
        self,
        monitor_id: int,
        price_cents: Optional[int],
        normal_price_cents: Optional[int],
        store: Optional[str],
        coupon: Optional[str],
        original_url: Optional[str],
        canonical_url: Optional[str],
        deal_fingerprint: str,
        title: str,
        raw_message_id: int,
        raw_chat_id: int,
        raw_chat_title: Optional[str],
        seen_at: str,
    ) -> int:
        async with self.connect() as conn:
            cur = await conn.execute(
                """
                INSERT INTO offers (
                    monitor_id, price_cents, normal_price_cents, store, coupon,
                    original_url, canonical_url, deal_fingerprint, title,
                    raw_message_id, raw_chat_id, raw_chat_title,
                    first_seen_at, last_seen_at, sightings_count, notification_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'pending')
                """,
                (
                    monitor_id,
                    price_cents,
                    normal_price_cents,
                    store,
                    coupon,
                    original_url,
                    canonical_url,
                    deal_fingerprint,
                    title,
                    raw_message_id,
                    raw_chat_id,
                    raw_chat_title,
                    seen_at,
                    seen_at,
                ),
            )
            offer_id = cur.lastrowid
            await conn.commit()
            return offer_id  # type: ignore

    async def register_offer_sighting(
        self,
        offer_id: int,
        chat_id: int,
        chat_title: str,
        message_id: int,
        price_cents: Optional[int],
        seen_at: str,
        raw_text: str,
    ) -> None:
        async with self.connect() as conn:
            await conn.execute(
                """
                INSERT INTO offer_sightings (
                    offer_id, chat_id, chat_title, message_id, price_cents, seen_at, raw_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (offer_id, chat_id, chat_title, message_id, price_cents, seen_at, raw_text),
            )
            await conn.execute(
                """
                UPDATE offers
                SET sightings_count = sightings_count + 1,
                    last_seen_at = ?
                WHERE id = ?
                """,
                (seen_at, offer_id),
            )
            await conn.commit()

    async def update_offer_price(self, offer_id: int, new_price_cents: int, seen_at: str) -> None:
        async with self.connect() as conn:
            await conn.execute(
                """
                UPDATE offers
                SET price_cents = ?,
                    last_seen_at = ?,
                    notification_status = 'pending'
                WHERE id = ?
                """,
                (new_price_cents, seen_at, offer_id),
            )
            await conn.commit()

    async def mark_offer_ignored(self, offer_id: int) -> bool:
        async with self.connect() as conn:
            cur = await conn.execute(
                "UPDATE offers SET ignored_by_user = 1 WHERE id = ?", (offer_id,)
            )
            await conn.commit()
            return cur.rowcount > 0

    async def get_offer(self, offer_id: int) -> Optional[OfferRecord]:
        async with self.connect() as conn:
            async with conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)) as cur:
                r = await cur.fetchone()
                if not r:
                    return None
                return self._row_to_offer(r)

    # --- OUTBOX ---

    async def enqueue_notification(
        self, offer_id: int, chat_id: int, text: str, buttons_json: Optional[str] = None
    ) -> int:
        now = utc_now_iso()
        async with self.connect() as conn:
            cur = await conn.execute(
                """
                INSERT INTO notification_outbox (
                    offer_id, chat_id, text, buttons_json, status, created_at
                ) VALUES (?, ?, ?, ?, 'pending', ?)
                """,
                (offer_id, chat_id, text, buttons_json, now),
            )
            outbox_id = cur.lastrowid
            await conn.commit()
            return outbox_id  # type: ignore

    async def fetch_pending_outbox(self, limit: int = 20) -> List[Dict[str, Any]]:
        async with self.connect() as conn:
            async with conn.execute(
                """
                SELECT * FROM notification_outbox
                WHERE status = 'pending' AND (retry_at IS NULL OR retry_at <= ?)
                ORDER BY id ASC LIMIT ?
                """,
                (utc_now_iso(), limit),
            ) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]

    async def mark_notification_sent(
        self, outbox_id: int, offer_id: int, message_id: Optional[int] = None
    ) -> None:
        now = utc_now_iso()
        async with self.connect() as conn:
            await conn.execute(
                """
                UPDATE notification_outbox
                SET status = 'sent', sent_at = ?
                WHERE id = ?
                """,
                (now, outbox_id),
            )
            await conn.execute(
                """
                UPDATE offers
                SET notification_status = 'sent', notification_message_id = ?
                WHERE id = ?
                """,
                (message_id, offer_id),
            )
            await conn.commit()

    async def schedule_notification_retry(
        self, outbox_id: int, error: str, delay: float, *, pause_chat_id: Optional[int] = None
    ) -> None:
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
        async with self.connect() as conn:
            await conn.execute(
                """
                UPDATE notification_outbox
                SET attempts = attempts + 1, last_error = ?, retry_at = ?
                WHERE id = ?
                """,
                (error, retry_at, outbox_id),
            )
            if pause_chat_id is not None:
                await conn.execute(
                    """
                    UPDATE notification_outbox SET retry_at = ?
                    WHERE chat_id = ? AND status = 'pending'
                        AND (retry_at IS NULL OR retry_at < ?)
                    """,
                    (retry_at, pause_chat_id, retry_at),
                )
            await conn.commit()

    async def mark_notification_failed(self, outbox_id: int, error: str) -> None:
        async with self.connect() as conn:
            await conn.execute(
                """
                UPDATE notification_outbox
                SET attempts = attempts + 1, last_error = ?, status = 'failed'
                WHERE id = ?
                """,
                (error, outbox_id),
            )
            await conn.commit()

    # --- ESTATÍSTICAS E HISTÓRICO ---

    async def get_monitor_stats(self, monitor_id: int) -> Dict[str, Any]:
        async with self.connect() as conn:
            # Menor preço, preço médio e total de ofertas distintas com preço registrado
            async with conn.execute(
                """
                SELECT
                    MIN(price_cents) as min_price_cents,
                    AVG(price_cents) as avg_price_cents,
                    MAX(last_seen_at) as last_seen_at,
                    COUNT(id) as total_offers
                FROM offers
                WHERE monitor_id = ? AND price_cents IS NOT NULL AND price_cents > 0
                """,
                (monitor_id,),
            ) as cur:
                summary = dict(await cur.fetchone())  # type: ignore

            # Grupos que mais publicaram essa oferta
            async with conn.execute(
                """
                SELECT s.chat_title, COUNT(s.id) as sightings
                FROM offer_sightings s
                JOIN offers o ON s.offer_id = o.id
                WHERE o.monitor_id = ?
                GROUP BY s.chat_title
                ORDER BY sightings DESC
                LIMIT 5
                """,
                (monitor_id,),
            ) as cur:
                top_sources = [dict(r) for r in await cur.fetchall()]

        return {
            "min_price_cents": summary.get("min_price_cents"),
            "avg_price_cents": int(summary["avg_price_cents"])
            if summary.get("avg_price_cents") is not None
            else None,
            "last_seen_at": summary.get("last_seen_at"),
            "total_offers": summary.get("total_offers", 0),
            "top_sources": top_sources,
        }

    async def get_recent_offers_for_monitor(
        self, monitor_id: int, limit: int = 10
    ) -> List[OfferRecord]:
        async with self.connect() as conn:
            async with conn.execute(
                """
                SELECT * FROM offers
                WHERE monitor_id = ?
                ORDER BY last_seen_at DESC
                LIMIT ?
                """,
                (monitor_id, limit),
            ) as cur:
                rows = await cur.fetchall()
                return [self._row_to_offer(r) for r in rows]

    # --- BACKUP SEGURO ONLINE ---

    async def vacuum_into_backup(self, backup_target_path: Path) -> None:
        """Executa VACUUM INTO para criar uma cópia consistente e limpa do banco em execução."""
        backup_target_path.parent.mkdir(parents=True, exist_ok=True)
        if backup_target_path.exists():
            backup_target_path.unlink()

        async with self.connect() as conn:
            # VACUUM INTO gera snapshot atômico independente do WAL
            safe_target = str(backup_target_path.resolve()).replace("'", "''")
            await conn.execute(f"VACUUM INTO '{safe_target}'")
