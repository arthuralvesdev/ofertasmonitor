"""Módulo para extração robusta de preços em centavos, cupons e identificação de lojas."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple
from urllib.parse import urlparse

from app.text_utils import URL_REGEX, extract_urls, is_commercial_url, strip_accents

# Mapeamento de domínios conhecidos para nomes padronizados de lojas
DOMAIN_STORE_MAP = {
    "kabum.com.br": "Kabum",
    "amazon.com.br": "Amazon",
    "amzn.to": "Amazon",
    "amazon.com": "Amazon",
    "link.amazon": "Amazon",
    "terabyteshop.com.br": "Terabyte",
    "terabyte.com.br": "Terabyte",
    "pichau.com.br": "Pichau",
    "mercadolivre.com.br": "Mercado Livre",
    "mercadolivre.com": "Mercado Livre",
    "meli.la": "Mercado Livre",
    "magazineluiza.com.br": "Magazine Luiza",
    "magalu.com": "Magazine Luiza",
    "aliexpress.com": "AliExpress",
    "s.click.aliexpress.com": "AliExpress",
    "casasbahia.com.br": "Casas Bahia",
    "shopee.com.br": "Shopee",
    "shope.ee": "Shopee",
    "fastshop.com.br": "Fast Shop",
    "dell.com": "Dell",
    "samsung.com": "Samsung",
    "girafa.com.br": "Girafa",
    "pontofrio.com.br": "Ponto Frio",
    "extra.com.br": "Extra",
    "submarino.com.br": "Submarino",
    "americanas.com.br": "Americanas",
}

# Palavras de ruído que não devem ser confundidas com cupons
COUPON_STOPWORDS = {
    "PIX",
    "BOLETO",
    "CARTAO",
    "FRETE",
    "GRATIS",
    "KABUM",
    "AMAZON",
    "TERABYTE",
    "PICHAU",
    "SHOPEE",
    "MERCADOLIVRE",
    "MAGALU",
    "ALIEXPRESS",
    "CASASBAHIA",
    "FASTSHOP",
    "DELL",
    "SAMSUNG",
    "OFERTA",
    "PROMO",
    "LINK",
    "AQUI",
    "RESGATE",
    "CARRINHO",
    "VALOR",
    "PRECO",
    "DESCONTO",
    "AVISTA",
    "PARCELADO",
    "APP",
    "SITE",
}


@dataclass
class ParsedOfferDetails:
    """Detalhes extraídos de uma mensagem promocional ou anúncio de cupom."""

    price_cents: Optional[int]
    normal_price_cents: Optional[int]
    is_installment_only: bool
    coupon: Optional[str]
    store: Optional[str]
    is_coupon_drop: bool = False
    discount_description: Optional[str] = None
    redeem_url: Optional[str] = None
    cart_url: Optional[str] = None

def parse_brl_to_cents(price_str: str) -> Optional[int]:
    """
    Converte uma string contendo representação monetária brasileira em centavos inteiros.
    Exemplos:
      '2.199,90' -> 219990
      '2.199'    -> 219900
      '699,00'   -> 69900
      '699'      -> 69900
    """
    if not price_str:
        return None

    clean = price_str.strip()
    # Remove qualquer caractere que não seja dígito, vírgula ou ponto
    clean = re.sub(r"[^\d.,]", "", clean)
    if not clean:
        return None

    try:
        # Caso padrão brasileiro: 1.299,99 ou 299,99
        if "," in clean and "." in clean:
            # 1.234,56 -> tira pontos de milhar e substitui vírgula decimal
            clean = clean.replace(".", "").replace(",", ".")
            val_float = float(clean)
            return int(round(val_float * 100))

        if "," in clean:
            parts = clean.split(",")
            # Se a parte após a vírgula tem 2 dígitos -> é centavos (ex: 699,90)
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                val_float = float(clean.replace(",", "."))
                return int(round(val_float * 100))
            # Caso contrário, vírgula usada como milhar acidental
            clean = clean.replace(",", "")
            return int(clean) * 100

        if "." in clean:
            parts = clean.split(".")
            # Se a parte após o ponto tem 3 dígitos -> é milhar (ex: 2.199)
            if len(parts) == 2 and len(parts[1]) == 3:
                return int(parts[0] + parts[1]) * 100
            # Se tem 2 dígitos -> centavos com ponto (ex: 299.90)
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                val_float = float(clean)
                return int(round(val_float * 100))
            # Caso 1.234.567
            clean = clean.replace(".", "")
            return int(clean) * 100

        # Apenas dígitos inteiros (ex: 699 ou 2199)
        return int(clean) * 100
    except (ValueError, OverflowError):
        return None


def extract_coupon(text: str) -> Optional[str]:
    """Extrai código de cupom de desconto usando padrões contextuais."""
    if not text:
        return None

    # 1. Prioridade máxima: 'Cupom: XYZ' ou 'Código: XYZ' explícito
    explicit_pat = re.compile(r"(?i)\b(?:cupom|c[oó]digo)\s*[:\-]\s*([A-Z0-9_\-]{3,25})\b")
    for match in explicit_pat.finditer(text):
        candidate = match.group(1).strip().upper()
        if candidate not in COUPON_STOPWORDS and len(candidate) >= 3:
            return candidate

    # 2. Padrões alternativos secundários
    patterns = [
        r"(?i)\b(?:use|aplique|com)\s+o\s+cupom\s*[:\-]?\s*([A-Z0-9_\-]{3,25})\b",
        r"(?i)\bcupom(?:\s*de\s*desconto)?(?:\s+é|\s+e|\s+no\s+carrinho)\s*[:\-]?\s*([A-Z0-9_\-]{3,25})\b",
        r"(?i)\bcupom\s+([A-Z0-9_\-]{3,25})\b",
    ]

    for pat in patterns:
        for match in re.finditer(pat, text):
            candidate = match.group(1).strip().upper()
            if candidate not in COUPON_STOPWORDS and len(candidate) >= 3:
                if not candidate.isdigit() or len(candidate) <= 5:
                    return candidate

    return None


_DISCOUNT_PATTERN = re.compile(
    r"(?i)(?:R\$\s*[\d.,]+|\d{1,2}%)\s*(?:off|de\s+desconto)"
    r"(?:\s+(?:em|acima\s+de|pra|para|nas?\s+compras?)\s+[^\n\r]+)?",
)


def extract_discount_condition(text: str) -> Optional[str]:
    """Extrai regra de desconto promocional (ex: 'R$ 5,00 OFF em R$ 25,00' ou '15% OFF')."""
    match = _DISCOUNT_PATTERN.search(text)
    return match.group().strip() if match else None


_PURCHASE_CONTEXT = re.compile(
    r"\b(?:compre|comprar|resgate|resgatar|carrinho|link\s+(?:do\s+produto|da\s+oferta|app|pc))\b",
    re.IGNORECASE,
)
_MEDIA_DOMAINS = ("youtube.com", "youtu.be", "tiktok.com", "twitch.tv")


def extract_purchase_urls(text: str) -> list[str]:
    """Aceita links de lojas e links intermediários com indicação de compra ou resgate."""
    urls = []
    previous_context = False
    for line in text.splitlines():
        if not line.strip():
            continue
        line_urls = extract_urls(line)
        context = bool(_PURCHASE_CONTEXT.search(URL_REGEX.sub("", line) if line_urls else line))
        for url in line_urls:
            if not is_commercial_url(url):
                continue
            host = urlparse(url).hostname.rstrip(".")
            if any(host == domain or host.endswith("." + domain) for domain in _MEDIA_DOMAINS):
                continue
            if context or previous_context or any(
                host == domain or host.endswith("." + domain) for domain in DOMAIN_STORE_MAP
            ):
                urls.append(url)
        previous_context = context and not line_urls
    return urls


def extract_coupon_links(text: str, urls: List[str]) -> Tuple[Optional[str], Optional[str]]:
    """Extrai tupla (redeem_url, cart_url) para alertas de cupons."""
    redeem_url = None
    cart_url = None
    eligible = set(urls)

    for line in text.splitlines():
        target_url = next((url for url in extract_urls(line) if url in eligible), None)
        if not target_url:
            continue

        if re.search(r"(?i)carrinho", line):
            cart_url = target_url
        elif re.search(r"(?i)(?:resgate|pegue|ative|cupom|aqui|link)", line) and not redeem_url:
            redeem_url = target_url

    if not redeem_url and urls:
        redeem_url = urls[0]

    return redeem_url, cart_url


def identify_store(text: str, urls: List[str]) -> Optional[str]:
    """Identifica o nome da loja a partir das URLs fornecidas ou de menções no texto."""
    # 1. Prioridade absoluta: domínio da URL canônica
    for url in urls:
        try:
            parsed = urlparse(url)
            netloc = parsed.netloc.lower()
            if netloc.startswith("www."):
                netloc = netloc[4:]

            for domain, store_name in DOMAIN_STORE_MAP.items():
                if netloc == domain or netloc.endswith("." + domain):
                    return store_name
        except Exception:
            continue

    # 2. Fallback: menções no texto
    normalized_text = strip_accents(text.lower())
    store_mentions = [
        (r"\bka\s*bum\b", "Kabum"),
        (r"\bterabyte(?:\s*shop)?\b", "Terabyte"),
        (r"\bpichau\b", "Pichau"),
        (r"\bamazon\b", "Amazon"),
        (r"\bmercado\s*livre\b", "Mercado Livre"),
        (r"\bmagalu\b|\bmagazine\s*luiza\b", "Magazine Luiza"),
        (r"\baliexpress\b", "AliExpress"),
        (r"\bcasas\s*bahia\b", "Casas Bahia"),
        (r"\bshopee\b", "Shopee"),
        (r"\bfast\s*shop\b", "Fast Shop"),
        (r"\bdell\b", "Dell"),
        (r"\bsamsung\b", "Samsung"),
    ]

    for pattern, name in store_mentions:
        if re.search(pattern, normalized_text):
            return name

    return None


def extract_price_details(text: str) -> Tuple[Optional[int], Optional[int], bool]:
    """
    Extrai o preço da oferta, preço normal (se houver) e indicador de parcelamento único.
    Retorna: (price_cents, normal_price_cents, is_installment_only)
    """
    if not text:
        return None, None, False

    clean_text = text

    # Padrão 1: "de R$ X por R$ Y"
    de_por_pattern = re.compile(
        r"(?i)\bde\s+(?:r\$\s*)?([\d.,]+)\s+(?:por|pra|para|sai\s+por)\s+(?:r\$\s*)?([\d.,]+)",
        re.UNICODE,
    )
    de_por_match = de_por_pattern.search(clean_text)
    if de_por_match:
        normal_val = parse_brl_to_cents(de_por_match.group(1))
        promo_val = parse_brl_to_cents(de_por_match.group(2))
        if promo_val:
            return promo_val, normal_val, False

    # Padrão 2: Parcelamento (ex: '10x de R$ 239,90' ou '12x R$ 199,00')
    installment_pattern = re.compile(
        r"(?i)\b(\d{1,2})\s*x\s*(?:de\s*)?(?:r\$\s*)?([\d.,]+)", re.UNICODE
    )
    installments = list(installment_pattern.finditer(clean_text))

    # Padrão 3: Preço à vista / PIX explícito
    pix_pattern = re.compile(
        r"(?i)(?:r\$\s*)?([\d.,]+)\s*(?:à\s*vista|a\s*vista|no\s*pix|no\s*boleto|em\s*1x|pix)\b",
        re.UNICODE,
    )
    pix_match = pix_pattern.search(clean_text)
    if pix_match:
        pix_cents = parse_brl_to_cents(pix_match.group(1))
        if pix_cents and pix_cents > 100:  # mais que 1 real
            return pix_cents, None, False

    # Padrão 4: Preço com cifrão explícito R$ XXX
    rs_pattern = re.compile(r"(?i)r\$\s*([\d.,]+)", re.UNICODE)
    rs_matches = list(rs_pattern.finditer(clean_text))

    # Se encontramos preços com R$, filtramos aqueles que são parcelas
    valid_rs_prices = []
    for m in rs_matches:
        cents = parse_brl_to_cents(m.group(1))
        if not cents or cents < 100:
            continue

        # Verifica se está imediatamente precedido por Nx (parcelamento)
        start_pos = m.start()
        prefix = clean_text[max(0, start_pos - 10) : start_pos].lower()
        if re.search(r"\d+\s*x\s*(?:de\s*)?$", prefix):
            continue

        # Verifica se é precedido por "de" (preço antigo)
        is_old = bool(re.search(r"\bde\s*$", prefix))

        valid_rs_prices.append((cents, is_old))

    if valid_rs_prices:
        # Se temos mais de um, o menor preço recente ou o que não for 'is_old' é o preço da oferta
        current_prices = [p for p, is_old in valid_rs_prices if not is_old]
        old_prices = [p for p, is_old in valid_rs_prices if is_old]

        promo_cents = current_prices[0] if current_prices else valid_rs_prices[0][0]
        normal_cents = old_prices[0] if old_prices else None
        return promo_cents, normal_cents, False

    # Se só encontrou parcelas e nada mais
    if installments:
        first_inst = installments[0]
        count = int(first_inst.group(1))
        inst_cents = parse_brl_to_cents(first_inst.group(2))
        if inst_cents:
            total_calc = count * inst_cents
            return total_calc, None, True

    return None, None, False


def parse_message_details(text: str, urls: Optional[List[str]] = None) -> ParsedOfferDetails:
    """Extrai de forma unificada preço, cupom, loja e dados de resgate de cupons."""
    found_urls = urls or []
    coupon = extract_coupon(text)
    price_text = _DISCOUNT_PATTERN.sub("", text)
    price_cents, normal_cents, is_inst_only = extract_price_details(price_text)
    store = identify_store(text, found_urls)
    discount_desc = extract_discount_condition(text)
    redeem_url, cart_url = extract_coupon_links(text, found_urls)

    is_coupon_drop = bool(
        coupon and price_cents is None and (
            discount_desc or (redeem_url and re.search(r"(?i)\b(?:resgate|resgatar|pegue|ative)\b", text))
        )
    )

    return ParsedOfferDetails(
        price_cents=price_cents,
        normal_price_cents=normal_cents,
        is_installment_only=is_inst_only,
        coupon=coupon,
        store=store,
        is_coupon_drop=is_coupon_drop,
        discount_description=discount_desc,
        redeem_url=redeem_url,
        cart_url=cart_url,
    )
