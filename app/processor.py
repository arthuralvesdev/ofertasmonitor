"""Processador assíncrono que consome mensagens do inbox, aplica regras e despacha notificações."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Optional

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from app.bot import (
    build_coupon_keyboard,
    build_deal_keyboard,
    format_coupon_message,
    format_deal_message,
)
from app.config import Settings
from app.db import Database
from app.dedupe import DeduplicationAction, evaluate_deduplication, generate_deal_fingerprint
from app.matcher import find_matching_monitors
from app.price_parser import parse_message_details
from app.text_utils import URL_REGEX, canonicalize_url, extract_urls, normalize_for_matching


logger = logging.getLogger(__name__)


def _extract_product_title(raw_text: str) -> Optional[str]:
    """Usa a primeira linha descritiva, sem preço, link ou metadados."""
    for line in raw_text.splitlines():
        line = re.sub(r"^[\W_]+", "", line)
        link = URL_REGEX.search(line)
        if link:
            line = line[: link.start()]
        line = re.split(r"(?i)(?:\b(?:de|por|apenas)\s+)?R\$\s*\d", line, maxsplit=1)[0]
        title = line.strip(" \t-–—:|*")
        label = normalize_for_matching(title)
        if not label or re.fullmatch(
            r"anuncio|apenas|(?:super )?(?:oferta|promocao)(?: (?:do dia|relampago|imperdivel))?",
            label,
        ):
            continue
        if re.match(r"^(?:cupom|codigo|link|preco|valor|frete|compre|resgate)\b", label):
            continue
        return title
    return None


class OfferProcessor:
    """Orquestra o ciclo de vida completo: Inbox -> Filtros -> Deduplicação -> Outbox -> Envio."""

    def __init__(self, settings: Settings, db: Database, bot: Bot):
        self.settings = settings
        self.db = db
        self.bot = bot
        self._running = False

    async def process_inbox_item(self, item: dict) -> None:
        """Processa uma única mensagem do inbox de forma determinística."""
        raw_text = item["raw_text"]
        chat_id = item["chat_id"]
        chat_title = item.get("chat_title") or str(chat_id)
        message_id = item["message_id"]
        posted_at = item["posted_at"]
        inbox_id = item["id"]

        # 1. Extrai URLs e canoniza a URL principal
        found_urls = extract_urls(raw_text)
        canonical_url = canonicalize_url(found_urls[0]) if found_urls else None
        original_url = found_urls[0] if found_urls else None

        # 2. Extrai preço, cupom e loja
        details = parse_message_details(raw_text, found_urls)

        # 3. Normaliza texto para busca por palavras-chave
        norm_text = normalize_for_matching(raw_text)

        # 4. Busca todos os monitores ativos
        monitors = await self.db.list_monitors(only_active=True)
        if not monitors:
            await self.db.mark_inbox_status(inbox_id, "ignored")
            return

        # 5. Avalia regras de matching
        matches = find_matching_monitors(
            monitors=monitors,
            raw_text=raw_text,
            normalized_text=norm_text,
            chat_id=chat_id,
            price_cents=details.price_cents,
            store=details.store,
            is_coupon_drop=details.is_coupon_drop,
        )
        if not matches:
            await self.db.mark_inbox_status(inbox_id, "ignored")
            return

        # Uma publicação de produto gera um cartão, mesmo se casar com vários monitores.
        product_title = None
        if not details.is_coupon_drop:
            matches = matches[:1]
            product_title = _extract_product_title(raw_text)

        # Processa a deduplicação e a notificação para os monitores selecionados.
        for match in matches:
            monitor = match.monitor
            title = monitor.name if details.is_coupon_drop else (
                product_title or "Não identificado no anúncio"
            )

            # Calcula a identidade única da oferta
            deal_fp = generate_deal_fingerprint(
                monitor_id=monitor.id,
                canonical_url=canonical_url,
                normalized_title=monitor.name,
                price_cents=details.price_cents,
                coupon=details.coupon,
                store=details.store,
                is_coupon_drop=details.is_coupon_drop,
            )
            # Avalia contra o banco de ofertas recentes
            action, existing_offer = await evaluate_deduplication(
                db=self.db,
                monitor_id=monitor.id,
                deal_fingerprint=deal_fp,
                canonical_url=canonical_url,
                price_cents=details.price_cents,
                window_hours=self.settings.deduplication_window_hours,
                is_coupon_drop=details.is_coupon_drop,
            )

            if action == DeduplicationAction.NEW_OFFER:
                # Oferta nova: grava no banco
                offer_id = await self.db.insert_offer(
                    monitor_id=monitor.id,
                    price_cents=details.price_cents,
                    normal_price_cents=details.normal_price_cents,
                    store=details.store,
                    coupon=details.coupon,
                    original_url=original_url,
                    canonical_url=canonical_url,
                    deal_fingerprint=deal_fp,
                    title=title,
                    raw_message_id=message_id,
                    raw_chat_id=chat_id,
                    raw_chat_title=chat_title,
                    seen_at=posted_at,
                )

                # Grava a primeira ocorrência (sighting)
                await self.db.register_offer_sighting(
                    offer_id=offer_id,
                    chat_id=chat_id,
                    chat_title=chat_title,
                    message_id=message_id,
                    price_cents=details.price_cents,
                    seen_at=posted_at,
                    raw_text=raw_text,
                )

                # Formata a mensagem HTML e enfileira no outbox
                if details.is_coupon_drop or monitor.category == "coupon":
                    msg_html = format_coupon_message(
                        store=details.store,
                        coupon=details.coupon or "CUPOM",
                        discount_desc=details.discount_description,
                        chat_title=chat_title,
                        seen_at=posted_at,
                        raw_text=raw_text,
                        tz_name=self.settings.timezone,
                    )
                    btn_payload = json.dumps(
                        {
                            "type": "coupon",
                            "redeem_url": details.redeem_url or original_url,
                            "cart_url": details.cart_url,
                        }
                    )
                else:
                    msg_html = format_deal_message(
                        title=title,
                        price_cents=details.price_cents,
                        normal_price_cents=details.normal_price_cents,
                        store=details.store,
                        coupon=details.coupon,
                        chat_title=chat_title,
                        seen_at=posted_at,
                        is_price_drop=False,
                        tz_name=self.settings.timezone,
                    )
                    btn_payload = None

                await self.db.enqueue_notification(
                    offer_id=offer_id,
                    chat_id=self.settings.admin_telegram_user_id,
                    text=msg_html,
                    buttons_json=btn_payload,
                )
                logger.info(
                    "Nova oferta gerada #%s para monitor '%s' (R$ %s)",
                    offer_id,
                    monitor.name,
                    f"{details.price_cents / 100:.2f}" if details.price_cents else "N/D",
                )

            elif action == DeduplicationAction.PRICE_DROP_NOTIFY:
                assert existing_offer is not None
                # Queda de preço: atualiza a oferta existente e re-notifica o usuário
                await self.db.update_offer_price(
                    offer_id=existing_offer.id,
                    new_price_cents=details.price_cents or 0,
                    seen_at=posted_at,
                )

                await self.db.register_offer_sighting(
                    offer_id=existing_offer.id,
                    chat_id=chat_id,
                    chat_title=chat_title,
                    message_id=message_id,
                    price_cents=details.price_cents,
                    seen_at=posted_at,
                    raw_text=raw_text,
                )

                msg_html = format_deal_message(
                    title=title,
                    price_cents=details.price_cents,
                    normal_price_cents=existing_offer.price_cents,  # preço anterior vira o "normal"
                    store=details.store or existing_offer.store,
                    coupon=details.coupon or existing_offer.coupon,
                    chat_title=chat_title,
                    seen_at=posted_at,
                    is_price_drop=True,
                    tz_name=self.settings.timezone,
                )
                await self.db.enqueue_notification(
                    offer_id=existing_offer.id,
                    chat_id=self.settings.admin_telegram_user_id,
                    text=msg_html,
                )

                logger.info(
                    "Queda de preço para oferta #%s '%s' (De R$ %s para R$ %s)",
                    existing_offer.id,
                    monitor.name,
                    f"{existing_offer.price_cents / 100:.2f}"
                    if existing_offer.price_cents
                    else "N/D",
                    f"{details.price_cents / 100:.2f}" if details.price_cents else "N/D",
                )

            else:
                # DUPLICATE_IGNORE: apenas registra ocorrência sem notificar
                assert existing_offer is not None
                await self.db.register_offer_sighting(
                    offer_id=existing_offer.id,
                    chat_id=chat_id,
                    chat_title=chat_title,
                    message_id=message_id,
                    price_cents=details.price_cents,
                    seen_at=posted_at,
                    raw_text=raw_text,
                )
                logger.debug(
                    "Oferta repetida ignorada para monitor '%s' (Oferta #%s)",
                    monitor.name,
                    existing_offer.id,
                )

        await self.db.mark_inbox_status(inbox_id, "processed")

    async def process_pending_inbox(self, limit: int = 50) -> int:
        """Processa um lote de mensagens pendentes no inbox."""
        items = await self.db.fetch_pending_inbox(limit=limit)
        count = len(items)
        for item in items:
            try:
                await self.process_inbox_item(item)
            except Exception as e:
                logger.exception("Erro ao processar item do inbox #%s: %s", item["id"], e)
                await self.db.mark_inbox_status(item["id"], "failed", error_message=str(e))
        return count

    async def process_pending_outbox(self, limit: int = 20) -> int:
        """Envia mensagens da fila de outbox para o Telegram privado com botões."""
        items = await self.db.fetch_pending_outbox(limit=limit)
        count = len(items)

        for item in items:
            outbox_id = item["id"]
            offer_id = item["offer_id"]
            chat_id = item["chat_id"]
            text = item["text"]

            keyboard = None
            btn_raw = item.get("buttons_json")
            if btn_raw:
                try:
                    btn_data = json.loads(btn_raw)
                    if btn_data.get("type") == "coupon":
                        keyboard = build_coupon_keyboard(
                            redeem_url=btn_data.get("redeem_url"),
                            cart_url=btn_data.get("cart_url"),
                            offer_id=offer_id,
                        )
                except Exception:
                    pass

            if keyboard is None:
                offer = await self.db.get_offer(offer_id)
                target_url = offer.original_url if offer else None
                keyboard = build_deal_keyboard(target_url, offer_id)
            try:
                sent = await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                    disable_web_page_preview=False,
                )
                await self.db.mark_notification_sent(outbox_id, offer_id, sent.message_id)
                logger.info("Notificação da oferta #%s enviada com sucesso (Msg ID %s)", offer_id, sent.message_id)
            except TelegramRetryAfter as e:
                logger.warning("Limite de taxa da Bot API! Aguardando %s segundos...", e.retry_after)
                await asyncio.sleep(e.retry_after)
                await self.db.mark_notification_failed(outbox_id, f"Rate limit: retry after {e.retry_after}s")
            except TelegramAPIError as e:
                logger.error("Erro da Bot API ao enviar notificação #%s: %s", outbox_id, e)
                await self.db.mark_notification_failed(outbox_id, str(e))
            except Exception as e:
                logger.exception("Erro inesperado ao enviar notificação #%s: %s", outbox_id, e)
                await self.db.mark_notification_failed(outbox_id, str(e))

        return count

    async def run_loop(self, poll_interval: float = 1.0) -> None:
        """Loop contínuo de processamento de filas com baixa latência e consumo mínimo."""
        self._running = True
        logger.info("Iniciando loop do processador assíncrono...")

        while self._running:
            try:
                processed_inbox = await self.process_pending_inbox(limit=50)
                processed_outbox = await self.process_pending_outbox(limit=20)

                # Se processou algo, faz nova volta imediata; se ocioso, descansa poll_interval
                if processed_inbox == 0 and processed_outbox == 0:
                    await asyncio.sleep(poll_interval)
                else:
                    await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Erro no loop do processador: %s", e)
                await asyncio.sleep(3.0)

        logger.info("Loop do processador finalizado.")

    def stop(self) -> None:
        self._running = False
