"""Processador assíncrono que consome mensagens do inbox, aplica regras e despacha notificações."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Optional

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.types import InlineKeyboardButton
from telethon.tl.types import PeerChannel
from telethon.utils import resolve_id

from app.bot import (
    build_coupon_keyboard,
    build_deal_keyboard,
    format_coupon_message,
    format_deal_message,
)
from app.config import Settings
from app.db import Database
from app.dedupe import DeduplicationAction, evaluate_deduplication, generate_deal_fingerprint
from app.matcher import contains_term, find_matching_monitors
from app.price_parser import extract_purchase_urls, parse_message_details
from app.text_utils import URL_REGEX, canonicalize_url, is_commercial_url, normalize_for_matching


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


_CONVERSATION = re.compile(r"^(?:meu|minha|comprei|peguei|paguei|vendi|alguem|algum|alguma)\b")
_PRODUCT_CONTEXT = re.compile(r"\b(?:para|compativel|compativeis|compatibilidade)\b")


def _matches_product_title(keywords: list[str], title: str, main_title: str) -> bool:
    return all(contains_term(term, title) for term in keywords) and any(
        contains_term(term, main_title) for term in keywords
    )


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

        found_urls = extract_purchase_urls(raw_text)
        original_url = found_urls[0] if found_urls else None
        details = parse_message_details(raw_text, found_urls)
        product_title = None
        if not details.is_coupon_drop:
            if details.price_cents is None or original_url is None:
                await self.db.mark_inbox_status(inbox_id, "ignored")
                return
            product_title = _extract_product_title(raw_text)
            if not product_title or _CONVERSATION.match(normalize_for_matching(product_title)):
                await self.db.mark_inbox_status(inbox_id, "ignored")
                return
        canonical_url = canonicalize_url(original_url) if original_url else None

        norm_text = normalize_for_matching(raw_text)
        if _CONVERSATION.match(norm_text):
            await self.db.mark_inbox_status(inbox_id, "ignored")
            return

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
        if product_title:
            normalized_title = normalize_for_matching(product_title)
            main_title = _PRODUCT_CONTEXT.split(normalized_title, maxsplit=1)[0]
            matches = [
                match for match in matches
                if _matches_product_title(match.monitor.required_keywords, normalized_title, main_title)
            ][:1]
        if not matches:
            await self.db.mark_inbox_status(inbox_id, "ignored")
            return

        source_id, source_type = resolve_id(chat_id)
        source_url = (
            f"https://t.me/c/{source_id}/{message_id}" if source_type is PeerChannel else None
        )
        source_buttons = {"source_url": source_url} if source_url else {}
        deal_payload = json.dumps({"offer_url": original_url, **source_buttons})

        # Processa a deduplicação e a notificação para os monitores selecionados.
        for match in matches:
            monitor = match.monitor
            title = product_title or monitor.name

            # Calcula a identidade única da oferta
            deal_fp = generate_deal_fingerprint(
                monitor_id=monitor.id,
                canonical_url=canonical_url,
                normalized_title=title,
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
                            **source_buttons,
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
                    btn_payload = deal_payload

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

            elif action in (DeduplicationAction.PRICE_FOUND_NOTIFY, DeduplicationAction.PRICE_DROP_NOTIFY):
                assert existing_offer is not None and details.price_cents is not None
                is_price_drop = action is DeduplicationAction.PRICE_DROP_NOTIFY
                await self.db.update_offer_price(
                    offer_id=existing_offer.id,
                    new_price_cents=details.price_cents,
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
                    normal_price_cents=(
                        existing_offer.price_cents if is_price_drop else details.normal_price_cents
                    ),
                    store=details.store or existing_offer.store,
                    coupon=details.coupon or existing_offer.coupon,
                    chat_title=chat_title,
                    seen_at=posted_at,
                    is_price_drop=is_price_drop,
                    tz_name=self.settings.timezone,
                )
                await self.db.enqueue_notification(
                    offer_id=existing_offer.id,
                    chat_id=self.settings.admin_telegram_user_id,
                    text=msg_html,
                    buttons_json=deal_payload,
                )

                logger.info(
                    "%s para oferta #%s '%s' (R$ %.2f)",
                    "Queda de preço" if is_price_drop else "Primeiro preço identificado",
                    existing_offer.id, monitor.name, details.price_cents / 100,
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

            try:
                btn_data = json.loads(item["buttons_json"]) if item["buttons_json"] else {}
            except json.JSONDecodeError:
                logger.warning("Botões inválidos na notificação #%s", outbox_id)
                btn_data = {}
            if not isinstance(btn_data, dict):
                btn_data = {}
            source_url = btn_data.get("source_url")
            if btn_data.get("type") == "coupon":
                redeem_url = btn_data.get("redeem_url")
                cart_url = btn_data.get("cart_url")
                keyboard = build_coupon_keyboard(
                    redeem_url if redeem_url and is_commercial_url(redeem_url) else None,
                    cart_url if cart_url and is_commercial_url(cart_url) else None,
                    offer_id,
                )
            else:
                if "offer_url" in btn_data:
                    target_url = btn_data["offer_url"]
                else:
                    offer = await self.db.get_offer(offer_id)
                    target_url = offer.original_url if offer else None
                keyboard = build_deal_keyboard(
                    target_url if target_url and is_commercial_url(target_url) else None, offer_id
                )
            if source_url:
                keyboard.inline_keyboard.append(
                    [InlineKeyboardButton(text="📨 ABRIR MENSAGEM ORIGINAL", url=source_url)]
                )

            try:
                sent = await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                    disable_web_page_preview=False,
                )
            except TelegramRetryAfter as e:
                logger.warning("Limite de taxa da Bot API: tentar novamente em %s s", e.retry_after)
                await self.db.schedule_notification_retry(
                    outbox_id, str(e), e.retry_after, pause_chat_id=chat_id
                )
                break
            except (TelegramNetworkError, TelegramServerError) as e:
                delay = 2 ** min(item["attempts"] + 1, 8)
                logger.warning("Falha temporária na notificação #%s; nova tentativa em %s s", outbox_id, delay)
                await self.db.schedule_notification_retry(outbox_id, str(e), delay)
            except TelegramAPIError as e:
                logger.error("Erro da Bot API ao enviar notificação #%s: %s", outbox_id, e)
                await self.db.mark_notification_failed(outbox_id, str(e))
            else:
                await self.db.mark_notification_sent(outbox_id, offer_id, sent.message_id)
                logger.info("Notificação da oferta #%s enviada com sucesso (Msg ID %s)", offer_id, sent.message_id)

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
