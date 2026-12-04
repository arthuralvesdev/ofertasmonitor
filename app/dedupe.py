"""Motor de deduplicação, fingerprints estáveis e janelas temporais de ofertas."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional, Tuple

from app.db import Database, OfferRecord
from app.text_utils import normalize_for_matching


class DeduplicationAction(str, Enum):
    NEW_OFFER = "new_offer"
    DUPLICATE_IGNORE = "duplicate_ignore"
    PRICE_DROP_NOTIFY = "price_drop_notify"
    PRICE_FOUND_NOTIFY = "price_found_notify"


def generate_deal_fingerprint(
    monitor_id: int,
    canonical_url: Optional[str],
    normalized_title: str,
    price_cents: Optional[int],
    coupon: Optional[str],
    store: Optional[str],
    is_coupon_drop: bool = False,
) -> str:
    """
    Gera um hash único e determinístico para a identidade da oferta:
    - Para cupons de desconto: baseia-se em (monitor_id, store, coupon_code) para evitar
      duplicatas mesmo que canais diferentes usem links de afiliados diferentes.
    - Se houver canonical_url: baseia-se em (monitor_id, canonical_url, coupon)
    - Fallback sem URL: baseia-se em (monitor_id, store, coupon, título_resumido)
    """
    norm_coupon = (coupon or "").strip().upper()
    norm_store = (store or "").strip().lower()

    if is_coupon_drop and norm_coupon:
        base_raw = f"{monitor_id}|coupon|store:{norm_store}|code:{norm_coupon}"
        return hashlib.sha256(base_raw.encode("utf-8")).hexdigest()[:32]

    if canonical_url and canonical_url.strip():
        base_raw = f"{monitor_id}|url:{canonical_url.strip()}|cupom:{norm_coupon}"
    else:
        # Pega os primeiros 8 tokens do título normalizado para estabilidade
        tokens = normalize_for_matching(normalized_title).split()[:8]
        token_str = " ".join(tokens)
        base_raw = (
            f"{monitor_id}|store:{norm_store}|cupom:{norm_coupon}|tokens:{token_str}"
        )

    return hashlib.sha256(base_raw.encode("utf-8")).hexdigest()[:32]

async def evaluate_deduplication(
    db: Database,
    monitor_id: int,
    deal_fingerprint: str,
    canonical_url: Optional[str],
    price_cents: Optional[int],
    window_hours: int = 24,
    is_coupon_drop: bool = False,
) -> Tuple[DeduplicationAction, Optional[OfferRecord]]:
    """
    Avalia a oferta contra o histórico recente no banco SQLite:
    - Se não existir nos últimos window_hours: NEW_OFFER
    - Se existir sem preço e a nova publicação trouxer um preço: PRICE_FOUND_NOTIFY
    - Se existir e o novo preço for estritamente menor: PRICE_DROP_NOTIFY
    - Se existir com o mesmo preço ou maior: DUPLICATE_IGNORE
    """
    now = datetime.now(timezone.utc)
    since_dt = now - timedelta(hours=window_hours)
    since_iso = since_dt.isoformat()

    # 1. Busca oferta existente pelo fingerprint
    existing = await db.find_recent_offer_by_fingerprint(
        monitor_id=monitor_id, deal_fingerprint=deal_fingerprint, since_iso=since_iso
    )

    # 2. Se não encontrou por fingerprint mas tem URL canônica, tenta por URL
    # (Apenas para produtos; cupons usam estritamente o código do cupom para não bloquear cupons novos com mesmo link genérico)
    if not is_coupon_drop and not existing and canonical_url and canonical_url.strip():
        existing = await db.find_recent_offer_by_canonical_url(
            monitor_id=monitor_id, canonical_url=canonical_url.strip(), since_iso=since_iso
        )

    if not existing:
        return DeduplicationAction.NEW_OFFER, None

    # Se a oferta já foi ignorada pelo usuário explicitamente, ignoramos novas menções
    if existing.ignored_by_user:
        return DeduplicationAction.DUPLICATE_IGNORE, existing

    # Comparação de preço para detectar queda real (price drop)
    old_cents = existing.price_cents
    if price_cents is not None:
        if old_cents is None:
            return DeduplicationAction.PRICE_FOUND_NOTIFY, existing
        if price_cents < old_cents:
            # Queda de preço real encontrada!
            return DeduplicationAction.PRICE_DROP_NOTIFY, existing

    return DeduplicationAction.DUPLICATE_IGNORE, existing
