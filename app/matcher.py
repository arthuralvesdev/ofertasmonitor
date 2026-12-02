"""Módulo de validação de filtros e matching de mensagens com produtos monitorados."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from app.db import MonitorRecord
from app.text_utils import normalize_for_matching


@dataclass
class MatchDecision:
    """Resultado da avaliação de uma mensagem contra um monitor."""

    monitor: MonitorRecord
    matched: bool
    reason: str
    matched_terms: List[str]


def contains_term(term: str, normalized_text: str) -> bool:
    """
    Verifica se um termo ou grupo de sinônimos (separados por '|') está presente.
    Exemplo: 'ps5 | playstation 5' retorna True se QUALQUER um dos sinônimos estiver presente.
    """
    if not term or not normalized_text:
        return False

    # Se contiver pipe '|' ou barra '/', avalia como condição OU (sinônimos)
    if "|" in term or "/" in term:
        variants = re.split(r"\s*[|/]\s*", term)
        return any(contains_term(v, normalized_text) for v in variants if v.strip())

    norm_term = normalize_for_matching(term)
    if not norm_term:
        return False

    # Escapa caracteres especiais de regex
    escaped_term = re.escape(norm_term)

    # Permite que múltiplos espaços no termo casem com um espaço no texto
    pattern_str = r"\b" + re.sub(r"\\\s+", r"\\s+", escaped_term) + r"\b"
    return bool(re.search(pattern_str, normalized_text))

def evaluate_monitor(
    monitor: MonitorRecord,
    raw_text: str,
    normalized_text: str,
    chat_id: int,
    price_cents: Optional[int],
    store: Optional[str],
    is_coupon_drop: bool = False,
) -> MatchDecision:
    """
    Avalia se uma mensagem atende a todos os critérios e filtros de um monitor:
    1. Monitor ativo
    2. Categoria (produto comum ou anúncio de cupom)
    3. Fonte permitida (se especificada)
    4. Loja permitida (se especificada)
    5. Nenhuma palavra ignorada / proibida presente
    6. Todas as palavras / conceitos obrigatórios presentes
    7. Preço dentro do teto máximo (se estipulado)
    """
    if not monitor.is_active:
        return MatchDecision(
            monitor=monitor,
            matched=False,
            reason="Monitor está pausado/desativado.",
            matched_terms=[],
        )

    # Verificação de categoria de cupom
    if monitor.category == "coupon":
        if not is_coupon_drop:
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason="Mensagem não é um anúncio de cupom.",
                matched_terms=[],
            )

        # Se monitor exige lojas específicas
        if monitor.allowed_stores and store:
            store_lower = store.lower()
            if not any(s.lower() in store_lower for s in monitor.allowed_stores):
                return MatchDecision(
                    monitor=monitor,
                    matched=False,
                    reason=f"Cupom da loja '{store}' não pertence às lojas autorizadas.",
                    matched_terms=[],
                )

        # Checa palavras de exclusão
        for exc in monitor.excluded_keywords:
            if contains_term(exc, normalized_text):
                return MatchDecision(
                    monitor=monitor,
                    matched=False,
                    reason=f"Palavra ignorada detectada no cupom: '{exc}'",
                    matched_terms=[],
                )

        # Se monitor é geral para qualquer cupom
        if any(w in {"todas", "geral", "tudo", "qualquer"} for w in monitor.required_keywords):
            return MatchDecision(
                monitor=monitor,
                matched=True,
                reason="Cupom detectado para monitor global.",
                matched_terms=["cupom"],
            )

        # Se monitor de cupom é para uma loja ou termo específico (ex: 'shopee')
        matched_terms = []
        for req in monitor.required_keywords:
            store_matches = store and contains_term(req, store.lower())
            text_matches = contains_term(req, normalized_text)
            if not (store_matches or text_matches):
                return MatchDecision(
                    monitor=monitor,
                    matched=False,
                    reason=f"Loja/termo do cupom ausente: '{req}'",
                    matched_terms=[],
                )
            matched_terms.append(req)

        return MatchDecision(
            monitor=monitor,
            matched=True,
            reason="Cupom compatível detectado com sucesso.",
            matched_terms=matched_terms,
        )

    # Se a mensagem for um anúncio exclusivo de cupom e o monitor for de produto comum,
    # só aceita se o produto estiver explicitamente citado no anúncio
    if is_coupon_drop and monitor.category != "coupon":
        # Se o monitor de produto exige termos específicos que não estão no texto
        for req in monitor.required_keywords:
            if not contains_term(req, normalized_text):
                return MatchDecision(
                    monitor=monitor,
                    matched=False,
                    reason="Anúncio de cupom sem menção ao produto procurado.",
                    matched_terms=[],
                )

    # 1. Filtro de fontes/grupos permitidos
    if monitor.allowed_sources:
        if chat_id not in monitor.allowed_sources:
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason=f"Grupo {chat_id} não está na lista de fontes permitidas do monitor.",
                matched_terms=[],
            )

    # 2. Filtro de lojas permitidas
    if monitor.allowed_stores:
        if not store:
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason="Loja da oferta não identificada e o monitor exige lojas específicas.",
                matched_terms=[],
            )
        store_lower = store.lower()
        allowed_stores_lower = [s.lower() for s in monitor.allowed_stores]
        if not any(allowed in store_lower for allowed in allowed_stores_lower):
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason=f"Loja '{store}' não autorizada para este monitor.",
                matched_terms=[],
            )

    # 3. Filtro de palavras ignoradas / excluídas (ex: case, adaptador, usado)
    for exc in monitor.excluded_keywords:
        if contains_term(exc, normalized_text):
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason=f"Palavra ignorada detectada: '{exc}'",
                matched_terms=[],
            )

    # 4. Filtro de termos obrigatórios (AND logic: todos os termos configurados devem existir)
    matched_terms = []
    for req in monitor.required_keywords:
        if not contains_term(req, normalized_text):
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason=f"Termo obrigatório ausente: '{req}'",
                matched_terms=[],
            )
        matched_terms.append(req)

    # Se não houver termos obrigatórios cadastrados por engano
    if not matched_terms and not monitor.required_keywords:
        return MatchDecision(
            monitor=monitor,
            matched=False,
            reason="Monitor sem termos obrigatórios configurados.",
            matched_terms=[],
        )

    # 5. Filtro de preço máximo
    if monitor.target_price_cents is not None:
        if price_cents is None:
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason="Preço da oferta não pôde ser determinado com segurança e monitor possui teto.",
                matched_terms=[],
            )
        if price_cents > monitor.target_price_cents:
            max_formatted = f"{monitor.target_price_cents / 100:.2f}"
            price_formatted = f"{price_cents / 100:.2f}"
            return MatchDecision(
                monitor=monitor,
                matched=False,
                reason=f"Preço R$ {price_formatted} acima do teto estipulado de R$ {max_formatted}",
                matched_terms=[],
            )

    return MatchDecision(
        monitor=monitor,
        matched=True,
        reason="Critérios atendidos com sucesso.",
        matched_terms=matched_terms,
    )


def find_matching_monitors(
    monitors: List[MonitorRecord],
    raw_text: str,
    normalized_text: str,
    chat_id: int,
    price_cents: Optional[int],
    store: Optional[str],
    is_coupon_drop: bool = False,
) -> List[MatchDecision]:
    """Retorna todas as decisões de matching positivas para a lista de monitores."""
    matches = []
    for m in monitors:
        decision = evaluate_monitor(
            monitor=m,
            raw_text=raw_text,
            normalized_text=normalized_text,
            chat_id=chat_id,
            price_cents=price_cents,
            store=store,
            is_coupon_drop=is_coupon_drop,
        )
        if decision.matched:
            matches.append(decision)
    return matches
