"""Utilitários para normalização de texto, canonização de modelos e extração de URLs."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import List, Optional, Set
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo
# Conjunto de parâmetros comuns de rastreamento / tracking para remoção
TRACKING_QUERY_PARAMS: Set[str] = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "fbclid",
    "gclid",
    "gclsrc",
    "msclkid",
    "dclid",
    "zanpid",
    "srsltid",
    "aff_id",
    "affiliate_id",
    "mc_cid",
    "mc_eid",
    "igshid",
    "_hsenc",
    "_hsmi",
    "cmpid",
}

_COMMUNITY_HOSTS = (
    "t.me", "telegram.me", "telegram.dog", "whatsapp.com", "wa.me",
    "discord.gg", "discord.com", "instagram.com", "facebook.com",
)

# Regex para encontrar URLs em texto
URL_REGEX = re.compile(
    r"(?i)\b((?:https?://|www\d{0,3}[.]|[a-z0-9.\-]+[.][a-z]{2,4}/)(?:[^\s()<>]+|\(([^\s()<>]+|(\([^\s()<>]+\)))\))+(?:\(([^\s()<>]+|(\([^\s()<>]+\)))\)|[^\s`!()\[\]{};:'\".,<>?«»“”‘’]))"
)


def strip_accents(text: str) -> str:
    """Remove acentos e diacríticos mantendo caracteres ASCII equivalentes."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def normalize_for_matching(text: str) -> str:
    """
    Normaliza texto para comparação e busca:
    1. Converte para minúsculas
    2. Remove acentos
    3. Normaliza espaçamentos e hífens de tokens de tecnologia comuns:
       - '7800 x3d' / '7800-x3d' -> '7800x3d'
       - '2 tb' / '2-tb' -> '2tb'
       - '1 tb' -> '1tb'
       - '27"' / '27 pol' / '27 polegadas' -> '27pol'
       - 'nv-me' -> 'nvme'
    4. Remove caracteres especiais desnecessários mantendo espaçamento único
    """
    if not text:
        return ""

    lowered = text.lower()
    clean_accents = strip_accents(lowered)

    # Substitui caracteres de controle e quebras de linha por espaço
    text_spaces = re.sub(r"[\r\n\t]+", " ", clean_accents)

    # Normalização de capacidade (ex: '2 tb', '2-tb' -> '2tb')
    text_spaces = re.sub(r"\b(\d+)\s*[-_]?\s*(tb|gb|mb)\b", r"\1\2", text_spaces)

    # Normalização de polegadas (ex: '27"', '27 pol', '27 polegadas' -> '27pol')
    text_spaces = re.sub(r'(?:\b(\d+)\s*pol(?:egadas?)?\b|\b(\d+)\s*")', r"\1\2pol", text_spaces)

    # Normalização de processadores e GPUs comuns (ex: '7800 x3d' -> '7800x3d')
    text_spaces = re.sub(r"\b(\d{4,5})\s*[-_]?\s*(x3d|xtx?|ti|super)\b", r"\1\2", text_spaces)

    # Normalização de termos compostos
    # Normalização de termos compostos e consoles
    text_spaces = re.sub(r"\bnv[-_\s]?me\b", "nvme", text_spaces)
    text_spaces = re.sub(r"\bair[-_\s]?fryer\b", "airfryer", text_spaces)
    text_spaces = re.sub(r"\bplay\s*station\s*5\b", "ps5", text_spaces)
    text_spaces = re.sub(r"\bplay\s*station\s*4\b", "ps4", text_spaces)
    text_spaces = re.sub(r"\bnintendo\s*switch\b", "switch", text_spaces)
    # Substitui pontuações irrelevantes por espaço
    text_spaces = re.sub(r"[^\w\s]", " ", text_spaces)

    # Colapsa múltiplos espaços
    normalized = re.sub(r"\s+", " ", text_spaces).strip()

    return normalized


def extract_urls(text: str) -> List[str]:
    """Extrai todas as URLs válidas encontradas no texto."""
    if not text:
        return []

    found = []
    for match in URL_REGEX.finditer(text):
        raw_url = match.group(0)
        if not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url
        found.append(raw_url)
    return found


def is_commercial_url(url: str) -> bool:
    """Exclui links de comunidades sem descartar lojas ou encurtadores desconhecidos."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError:
        return False
    return bool(
        parsed.scheme in ("http", "https")
        and host and not any(host == domain or host.endswith("." + domain) for domain in _COMMUNITY_HOSTS)
    )


def canonicalize_url(url: str) -> str:
    """
    Canoniza uma URL para deduplicação confiável:
    - Esquema e domínio em minúsculas
    - Remoção de fragmento (#hash)
    - Remoção de parâmetros de tracking (utm_*, fbclid, etc.)
    - Ordenação estável dos parâmetros restantes
    - Normalização de barra final no caminho
    """
    if not url:
        return ""

    try:
        parsed = urlparse(url.strip())
        if not parsed.scheme or not parsed.netloc:
            return url.strip()

        scheme = parsed.scheme.lower()
        netloc = parsed.netloc.lower()

        # Remove porta padrão se explícita
        if (scheme == "http" and netloc.endswith(":80")) or (
            scheme == "https" and netloc.endswith(":443")
        ):
            netloc = netloc.rsplit(":", 1)[0]

        # Normaliza caminho
        path = parsed.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")

        # Filtra e ordena parâmetros de consulta
        clean_params = []
        if parsed.query:
            query_items = parse_qsl(parsed.query, keep_blank_values=False)
            for k, v in query_items:
                k_clean = k.strip().lower()
                if k_clean not in TRACKING_QUERY_PARAMS and not k_clean.startswith("utm_"):
                    clean_params.append((k, v))
            clean_params.sort(key=lambda x: x[0])

        new_query = urlencode(clean_params)

        # Remove fragmento (#)
        return urlunparse((scheme, netloc, path, parsed.params, new_query, ""))
    except Exception:
        return url.strip()


def format_local_timestamp(iso_str: Optional[str], tz_name: str = "America/Sao_Paulo") -> str:
    """
    Converte um timestamp ISO em UTC para o fuso horário local (ex: Horário de Brasília UTC-3)
    e formata no padrão brasileiro 'DD/MM/YYYY às HH:MM'.
    """
    if not iso_str:
        return "N/D"

    try:
        clean_iso = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean_iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        target_tz = ZoneInfo(tz_name)
        local_dt = dt.astimezone(target_tz)
        return local_dt.strftime("%d/%m/%Y às %H:%M")
    except Exception:
        return str(iso_str)[:16].replace("T", " ")
