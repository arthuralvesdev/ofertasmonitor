"""Bot privado do Telegram (aiogram 3) para gerenciamento de produtos e envio de notificações."""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Optional, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import Settings
from app.db import Database, MonitorRecord
from app.price_parser import parse_brl_to_cents
from app.text_utils import format_local_timestamp, normalize_for_matching
logger = logging.getLogger(__name__)


def _action(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def build_deal_keyboard(url: Optional[str], offer_id: int) -> InlineKeyboardMarkup:
    """Cria os botões de compra e ações do alerta de oferta."""
    buttons = []
    if url and url.startswith(("http://", "https://")):
        buttons.append([InlineKeyboardButton(text="🛒 ABRIR OFERTA", url=url)])

    buttons.append(
        [InlineKeyboardButton(text="🚫 IGNORAR ESTA OFERTA", callback_data=f"ignore:{offer_id}")]
    )
    buttons.append([_action("⚙️ Ver monitor", f"offer:monitor:{offer_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def build_coupon_keyboard(
    redeem_url: Optional[str], cart_url: Optional[str], offer_id: int
) -> InlineKeyboardMarkup:
    """Cria os botões de resgate, carrinho e ações do alerta de cupom."""
    buttons = []
    if redeem_url and redeem_url.startswith(("http://", "https://")):
        buttons.append([InlineKeyboardButton(text="🎟️ RESGATAR CUPOM", url=redeem_url)])
    if cart_url and cart_url.startswith(("http://", "https://")):
        buttons.append([InlineKeyboardButton(text="🛒 ABRIR CARRINHO", url=cart_url)])

    buttons.append(
        [InlineKeyboardButton(text="🚫 IGNORAR ESTE CUPOM", callback_data=f"ignore:{offer_id}")]
    )
    buttons.append([_action("⚙️ Ver monitor", f"offer:monitor:{offer_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def clean_coupon_context(raw_text: str) -> str:
    """
    Limpa o texto do anúncio de cupom para exibição concisa:
    - Mantém regras, valores mínimos e condições
    - Remove URLs cruas (já presentes nos botões)
    - Remove rodapés de divulgação/canais
    """
    if not raw_text:
        return ""

    clean_lines = []
    for line in raw_text.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        # Remove URLs soltas
        line_no_urls = re.sub(r"https?://\S+", "", line_s).strip()
        # Ignora linhas que eram puramente links ou spam de canal
        if re.search(r"(?i)(?:receba alertas|entre no canal|grupo vip|participe|parceiro|#ad)", line_s):
            continue
        if line_no_urls:
            clean_lines.append(line_no_urls)

    return "\n".join(clean_lines)


def format_coupon_message(
    store: Optional[str],
    coupon: str,
    discount_desc: Optional[str],
    chat_title: Optional[str],
    seen_at: str,
    raw_text: Optional[str] = None,
    tz_name: str = "America/Sao_Paulo",
) -> str:
    """Monta o template HTML seguro para alertas de cupons com regras, detalhes e citação."""
    lines = ["🎟️ <b>CUPOM DISPONÍVEL!</b>", ""]
    if store:
        lines.append(f"🏪 <b>Loja:</b> {html.escape(store)}")
    lines.append(f"🎟️ <b>Cupom:</b> <code>{html.escape(coupon)}</code> <i>(toque para copiar)</i>")
    if discount_desc:
        lines.append(f"🏷️ <b>Desconto / Condição:</b> <b>{html.escape(discount_desc)}</b>")

    # Adiciona a mensagem original limpa em bloco de citação nativo do Telegram
    if raw_text:
        context_text = clean_coupon_context(raw_text)
        if context_text:
            lines.append("")
            lines.append("📝 <b>Detalhes e Regras do Anúncio:</b>")
            lines.append(f"<blockquote>{html.escape(context_text)}</blockquote>")

    lines.append("")
    if chat_title:
        lines.append(f"📢 <b>Grupo:</b> {html.escape(chat_title)}")
    lines.append(f"⏰ <b>Horário:</b> {html.escape(format_local_timestamp(seen_at, tz_name))}")
    return "\n".join(lines)
def format_deal_message(
    title: str,
    price_cents: Optional[int],
    normal_price_cents: Optional[int],
    store: Optional[str],
    coupon: Optional[str],
    chat_title: Optional[str],
    seen_at: str,
    is_price_drop: bool = False,
    tz_name: str = "America/Sao_Paulo",
) -> str:
    """Monta o template HTML seguro da notificação."""
    header = "📉 <b>QUEDA DE PREÇO DETECTADA!</b>" if is_price_drop else "🔥 <b>OFERTA ENCONTRADA</b>"

    lines = [header, ""]
    lines.append(f"📦 <b>Produto:</b> {html.escape(title)}")

    if price_cents is not None:
        price_str = f"R$ {price_cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        lines.append(f"💰 <b>Preço:</b> {price_str}")

    if normal_price_cents is not None and normal_price_cents > (price_cents or 0):
        normal_str = (
            f"R$ {normal_price_cents / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        )
        lines.append(f"🏷️ <b>Preço normal:</b> <s>{normal_str}</s>")

    if store:
        lines.append(f"🏪 <b>Loja:</b> {html.escape(store)}")

    if coupon:
        lines.append(f"🎟️ <b>Cupom:</b> <code>{html.escape(coupon)}</code>")

    if chat_title:
        lines.append(f"📢 <b>Grupo:</b> {html.escape(chat_title)}")
    lines.append(f"⏰ <b>Horário:</b> {html.escape(format_local_timestamp(seen_at, tz_name))}")
    return "\n".join(lines)


class _AddMonitor(StatesGroup):
    name = State()
    price = State()


class _EditMonitor(StatesGroup):
    price = State()


def _guided_price(text: str) -> Optional[int]:
    price = re.sub(r"^r\$\s*", "", text.strip(), flags=re.IGNORECASE)
    if not re.fullmatch(r"(?:\d{1,9}(?:[,.]\d{1,2})?|\d{1,3}(?:\.\d{3}){1,2}(?:,\d{1,2})?)", price):
        return None
    return parse_brl_to_cents(price)


def create_bot_dispatcher(settings: Settings, db: Database) -> Tuple[Bot, Dispatcher]:
    """Cria e configura o Bot e Dispatcher do aiogram com verificação de administrador."""
    bot = Bot(token=settings.telegram_bot_token)
    dp = Dispatcher(events_isolation=SimpleEventIsolation())
    menu_keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Adicionar monitor", callback_data="menu:add")],
            [InlineKeyboardButton(text="Meus monitores", callback_data="menu:list")],
            [_action("📢 Fontes", "menu:sources")],
        ]
    )
    home_row = [_action("⌂ Menu principal", "menu:home")]
    monitor_list_row = [_action("‹ Meus monitores", "menu:list")]
    cancel_row = [InlineKeyboardButton(text="Cancelar", callback_data="menu:cancel")]
    cancel_keyboard = InlineKeyboardMarkup(inline_keyboard=[cancel_row])
    price_keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Sem limite de preço", callback_data="menu:skip_price")],
            cancel_row,
        ]
    )

    def is_admin(user_id: Optional[int]) -> bool:
        return user_id == settings.admin_telegram_user_id

    def can_use_menu(message: Message, user_id: Optional[int]) -> bool:
        return message.chat.type == ChatType.PRIVATE and is_admin(user_id)

    async def show_view(
        message: Message, text: str, rows: list[list[InlineKeyboardButton]], *, edit: bool = False
    ) -> None:
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows) if message.chat.type == ChatType.PRIVATE else None
        if not edit:
            await message.answer(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            return
        try:
            await message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message:
                raise

    async def show_menu(
        message: Message, text: str = "OfertasMonitor — o que você quer fazer?", *, edit: bool = False
    ) -> None:
        await show_view(message, text, menu_keyboard.inline_keyboard, edit=edit)

    async def begin_add(message: Message, state: FSMContext) -> None:
        await state.clear()
        prompt = await message.answer(
            "Digite o nome do produto que quer monitorar. Ex.: Console PlayStation 5 Slim.",
            reply_markup=cancel_keyboard,
        )
        await state.set_data({"prompt_id": prompt.message_id})
        await state.set_state(_AddMonitor.name)

    # --- COMANDOS ---

    @dp.message(CommandStart())
    @dp.message(Command("menu"))
    async def cmd_menu(message: Message, state: FSMContext) -> None:
        if not can_use_menu(message, message.from_user.id if message.from_user else None):
            return
        await state.clear()
        await show_menu(message)

    @dp.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        help_text = (
            "👋 <b>Bem-vindo ao OfertasMonitor!</b>\n\n"
            "Sistema conectado aos seus grupos para alertar promoções desejadas.\n\n"
            "<b>Comandos disponíveis:</b>\n"
            "<code>/menu</code> — Gerencia monitores e consulta fontes por botões\n"
            "➕ <code>/add \"Nome do Produto\" [preco_max]</code> — Cadastra monitor\n"
            "📋 <code>/list</code> — Lista monitores cadastrados\n"
            "🔍 <code>/show &lt;id&gt;</code> — Ver detalhes de um monitor\n"
            "❌ <code>/remove &lt;id&gt;</code> — Exclui um monitor\n"
            "⏸️ <code>/pause &lt;id&gt;</code> — Pausa alertas de um monitor\n"
            "▶️ <code>/resume &lt;id&gt;</code> — Reativa alertas de um monitor\n"
            "📊 <code>/stats &lt;id&gt;</code> — Histórico de menor preço e grupos\n"
            "📢 <code>/sources</code> — Lista canais e grupos na allowlist\n"
            "➕ <code>/addsource &lt;chat_id&gt; &lt;Nome&gt;</code> — Adiciona grupo\n"
            "➖ <code>/rmsource &lt;chat_id&gt;</code> — Desativa grupo\n"
            "🔑 <code>/words &lt;id&gt; termo1, termo2</code> — Termos obrigatórios\n"
            "🚫 <code>/ignore &lt;id&gt; termo1, termo2</code> — Termos ignorados\n"
            "💰 <code>/price &lt;id&gt; [valor/nenhum]</code> — Altera ou remove teto de preço\n"
            "🎟️ <code>/addcoupon &lt;loja/todas&gt;</code> — Monitora cupons de desconto (Shopee, etc.)\n"
        )
        await message.answer(help_text, parse_mode=ParseMode.HTML)

    @dp.message(Command("add"))
    async def cmd_add(message: Message, state: FSMContext) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        text = (message.text or "").strip()
        if len(text.split(maxsplit=1)) == 1:
            if message.chat.type == ChatType.PRIVATE:
                await begin_add(message, state)
            return
        # Aceita /add "Nome do Produto" 2200 ou /add "Nome" 2.199,90 ou /add Nome
        pattern = re.compile(r'^/add\s+(?:"([^"]+)"|(\S+))(?:\s+([\d.,]+))?', re.IGNORECASE)
        match = pattern.match(text)

        if not match:
            await message.answer(
                "⚠️ <b>Formato inválido!</b>\nUse: <code>/add \"Ryzen 7 7800X3D\" 2200</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        product_name = match.group(1) or match.group(2)
        raw_price = match.group(3)

        target_price_cents = parse_brl_to_cents(raw_price) if raw_price else None
        await save_monitor(message, state, product_name, target_price_cents)

    async def save_monitor(
        message: Message, state: FSMContext, product_name: str, target_price_cents: Optional[int]
    ) -> None:
        is_coupon = "cupom" in product_name.lower()
        category = "coupon" if is_coupon else None

        if is_coupon:
            # Identifica se o usuário citou alguma loja específica
            norm = normalize_for_matching(product_name).replace("cupom", "").strip()
            tokens = [t for t in norm.split() if len(t) > 1 and t not in {"de", "para", "com", "sem", "da", "do"}]
            required_keywords = tokens if tokens else ["todas"]
            allowed_stores = [t.title() for t in tokens] if tokens else []
        elif "|" in product_name:
            # Se o usuário usou | no nome, cada opção é tratada como sinônimo
            required_keywords = [product_name.strip()]
            allowed_stores = []
        else:
            norm = normalize_for_matching(product_name)
            # Filtra palavras curtas demais ou stop words
            tokens = [t for t in norm.split() if len(t) > 1 and t not in {"de", "para", "com", "sem"}]
            required_keywords = tokens if tokens else [norm]
            allowed_stores = []

        monitor_id = await db.add_monitor(
            name=product_name,
            target_price_cents=target_price_cents,
            required_keywords=required_keywords,
            excluded_keywords=[],
            allowed_stores=allowed_stores,
            category=category,
        )
        await state.clear()

        price_msg = (
            f"R$ {target_price_cents / 100:.2f}" if target_price_cents else "Sem limite de preço"
        )
        res = (
            f"✅ <b>Monitor #{monitor_id} criado com sucesso!</b>\n\n"
            f"📦 <b>Produto:</b> {html.escape(product_name)}\n"
            f"💰 <b>Preço máximo:</b> {price_msg}\n"
            f"🔑 <b>Palavras obrigatórias:</b> <code>{html.escape(', '.join(required_keywords))}</code>\n"
            f"🚫 <b>Palavras ignoradas:</b> <i>nenhuma</i>\n\n"
            f"Para personalizar palavras use: <code>/words {monitor_id} termo1, termo2</code>\n"
            f"Para adicionar exclusões use: <code>/ignore {monitor_id} case, adaptador, usado</code>"
        )
        await message.answer(res, parse_mode=ParseMode.HTML, reply_markup=menu_keyboard)

    @dp.message(Command("addcoupon"))
    async def cmd_addcoupon(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        text = (message.text or "").strip()
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            await message.answer(
                "Use: <code>/addcoupon &lt;loja/todas&gt;</code>\n\n"
                "<b>Exemplos:</b>\n"
                "• <code>/addcoupon Shopee</code> — Cupons da Shopee\n"
                "• <code>/addcoupon \"Mercado Livre\"</code> — Cupons do Mercado Livre\n"
                "• <code>/addcoupon Amazon</code> — Cupons da Amazon\n"
                "• <code>/addcoupon todas</code> — Cupons de qualquer loja",
                parse_mode=ParseMode.HTML,
            )
            return

        store_target = parts[1].strip().strip("\"'")
        store_lower = store_target.lower()

        if store_lower in {"todas", "geral", "tudo", "qualquer"}:
            name = "Cupons (Todas as Lojas)"
            keywords = ["todas"]
            allowed_stores = []
        else:
            name = f"Cupom {store_target.title()}"
            keywords = [store_lower]
            allowed_stores = [store_target.title()]

        monitor_id = await db.add_monitor(
            name=name,
            target_price_cents=None,
            required_keywords=keywords,
            allowed_stores=allowed_stores,
            category="coupon",
        )

        await message.answer(
            f"✅ <b>Monitor de Cupons #{monitor_id} ativado com sucesso!</b>\n\n"
            f"🏪 <b>Loja:</b> {html.escape(store_target.title())}\n"
            f"🎟️ Você receberá alertas sempre que novos cupons forem publicados nos seus canais com o link direto de resgate.\n\n"
            f"Para remover: <code>/remove {monitor_id}</code>",
            parse_mode=ParseMode.HTML,
        )

    @dp.message(Command("list"))
    async def cmd_list(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        await send_monitor_list(message)

    async def send_monitor_list(message: Message, page: int = 0, *, edit: bool = False) -> None:
        monitors = await db.list_monitors()
        if not monitors:
            await show_menu(message, "Nenhum monitor cadastrado.", edit=edit)
            return

        page_size = 8
        last_page = (len(monitors) - 1) // page_size
        page = min(page, last_page)
        lines = [f"📋 <b>MEUS MONITORES</b> · {page + 1}/{last_page + 1}", ""]
        rows = []
        for m in monitors[page * page_size:(page + 1) * page_size]:
            icon = "🟢" if m.is_active else "⏸️"
            price = f"R$ {m.target_price_cents / 100:.2f}" if m.target_price_cents else "sem teto"
            detail = "🎟️ Cupom" if m.category == "coupon" else price
            label = m.name[:40] + ("…" if len(m.name) > 40 else "")
            lines.append(f"{icon} <b>#{m.id}</b> {html.escape(label)} · {detail}")
            rows.append([_action(f"{icon} #{m.id} {label}", f"mon:open:{m.id}")])
        pages = []
        if page:
            pages.append(_action("‹ Anterior", f"mon:page:{page - 1}"))
        if page < last_page:
            pages.append(_action("Próxima ›", f"mon:page:{page + 1}"))
        if pages:
            rows.append(pages)
        rows.append(home_row)
        await show_view(message, "\n".join(lines), rows, edit=edit)

    @dp.message(Command("show"))
    async def cmd_show(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        parts = (message.text or "").split()
        if len(parts) < 2 or not parts[1].isdigit():
            await message.answer("Use: <code>/show &lt;id&gt;</code>", parse_mode=ParseMode.HTML)
            return

        m_id = int(parts[1])
        m = await db.get_monitor(m_id)
        if not m:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)
            return
        await show_monitor(message, m)

    async def show_monitor(message: Message, m: MonitorRecord, *, edit: bool = False) -> None:
        price_str = (
            f"R$ {m.target_price_cents / 100:.2f}" if m.target_price_cents else "Sem teto"
        )
        req_str = ", ".join(m.required_keywords) if m.required_keywords else "nenhum"
        exc_str = ", ".join(m.excluded_keywords) if m.excluded_keywords else "nenhum"
        stores_str = ", ".join(m.allowed_stores) if m.allowed_stores else "todas as lojas"

        res = (
            f"🔍 <b>DETALHES DO MONITOR #{m.id}</b>\n\n"
            f"📦 <b>Nome:</b> {html.escape(m.name)}\n"
            f"⚡ <b>Status:</b> {'🟢 Ativo' if m.is_active else '⏸️ Pausado'}\n"
            f"💰 <b>Preço máximo:</b> {price_str}\n"
            f"🔑 <b>Termos obrigatórios:</b> <code>{html.escape(req_str)}</code>\n"
            f"🚫 <b>Termos ignorados:</b> <code>{html.escape(exc_str)}</code>\n"
            f"🏪 <b>Lojas autorizadas:</b> {html.escape(stores_str)}\n"
            f"📅 <b>Criado em:</b> {html.escape(format_local_timestamp(m.created_at, settings.timezone))}"
        )
        status_action = _action("⏸️ Pausar", f"mon:pause:{m.id}") if m.is_active else _action(
            "▶️ Reativar", f"mon:resume:{m.id}"
        )
        controls = [status_action, _action("📊 Estatísticas", f"mon:stats:{m.id}")]
        rows = [controls]
        if m.category != "coupon":
            rows.append([_action("💰 Alterar teto de preço", f"mon:price:{m.id}")])
        await show_view(message, res, [*rows, monitor_list_row], edit=edit)

    @dp.message(Command("remove"))
    async def cmd_remove(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        parts = (message.text or "").split()
        if len(parts) < 2 or not parts[1].isdigit():
            await message.answer("Use: <code>/remove &lt;id&gt;</code>", parse_mode=ParseMode.HTML)
            return

        m_id = int(parts[1])
        deleted = await db.delete_monitor(m_id)
        if deleted:
            await message.answer(f"🗑️ Monitor #{m_id} removido.", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)

    @dp.message(Command("pause"))
    async def cmd_pause(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        parts = (message.text or "").split()
        if len(parts) < 2 or not parts[1].isdigit():
            await message.answer("Use: <code>/pause &lt;id&gt;</code>", parse_mode=ParseMode.HTML)
            return

        m_id = int(parts[1])
        updated = await db.set_monitor_active(m_id, False)
        if updated:
            await message.answer(f"⏸️ Monitor #{m_id} pausado.", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)

    @dp.message(Command("resume"))
    async def cmd_resume(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        parts = (message.text or "").split()
        if len(parts) < 2 or not parts[1].isdigit():
            await message.answer("Use: <code>/resume &lt;id&gt;</code>", parse_mode=ParseMode.HTML)
            return

        m_id = int(parts[1])
        updated = await db.set_monitor_active(m_id, True)
        if updated:
            await message.answer(f"▶️ Monitor #{m_id} reativado.", parse_mode=ParseMode.HTML)
        else:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)

    @dp.message(Command("words"))
    async def cmd_words(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        text = (message.text or "").strip()
        parts = text.split(maxsplit=2)
        if len(parts) < 3 or not parts[1].isdigit():
            await message.answer(
                "Use: <code>/words &lt;id&gt; termo1, termo2</code>", parse_mode=ParseMode.HTML
            )
            return

        m_id = int(parts[1])
        raw_words = parts[2]
        keywords = [w.strip().lower() for w in raw_words.split(",") if w.strip()]

        updated = await db.update_monitor_filters(m_id, required_keywords=keywords)
        if updated:
            words_fmt = ", ".join(keywords)
            await message.answer(
                f"✅ Termos obrigatórios do Monitor #{m_id} atualizados para:\n<code>{html.escape(words_fmt)}</code>",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)

    @dp.message(Command("ignore"))
    async def cmd_ignore(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        text = (message.text or "").strip()
        parts = text.split(maxsplit=2)
        if len(parts) < 3 or not parts[1].isdigit():
            await message.answer(
                "Use: <code>/ignore &lt;id&gt; termo1, termo2</code>\nEx: <code>/ignore 1 case, adaptador, usado</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        m_id = int(parts[1])
        raw_words = parts[2]
        keywords = [w.strip().lower() for w in raw_words.split(",") if w.strip()]

        updated = await db.update_monitor_filters(m_id, excluded_keywords=keywords)
        if updated:
            words_fmt = ", ".join(keywords)
            await message.answer(
                f"✅ Termos ignorados do Monitor #{m_id} atualizados para:\n<code>{html.escape(words_fmt)}</code>",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)

    @dp.message(Command("price"))
    async def cmd_price(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        text = (message.text or "").strip()
        parts = text.split()
        if len(parts) < 2 or not parts[1].isdigit():
            await message.answer(
                "Use: <code>/price &lt;id&gt; [valor]</code>\n\n"
                "<b>Exemplos:</b>\n"
                "• <code>/price 1 2200</code> — Define teto de R$ 2.200,00\n"
                "• <code>/price 1 nenhum</code> ou <code>/price 1 0</code> — Remove o teto (monitora qualquer preço)",
                parse_mode=ParseMode.HTML,
            )
            return

        m_id = int(parts[1])
        if len(parts) == 2 or parts[2].lower() in {"0", "nenhum", "null", "none", "remover", "sem"}:
            updated = await db.update_monitor_filters(m_id, clear_target_price=True)
            if updated:
                await message.answer(
                    f"✅ Teto de preço do Monitor #{m_id} <b>removido</b>!\n"
                    f"Agora você receberá alertas deste produto <b>independentemente do preço</b>.",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)
            return

        raw_price = parts[2]
        cents = parse_brl_to_cents(raw_price)
        if cents is None:
            await message.answer("Preço inválido. Ex: <code>/price 1 2200</code>", parse_mode=ParseMode.HTML)
            return

        updated = await db.update_monitor_filters(m_id, target_price_cents=cents)
        if updated:
            await message.answer(
                f"✅ Teto de preço do Monitor #{m_id} atualizado para <b>R$ {cents / 100:.2f}</b>!",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)

    @dp.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        parts = (message.text or "").split()
        if len(parts) < 2 or not parts[1].isdigit():
            await message.answer("Use: <code>/stats &lt;id&gt;</code>", parse_mode=ParseMode.HTML)
            return

        m_id = int(parts[1])
        m = await db.get_monitor(m_id)
        if not m:
            await message.answer(f"❌ Monitor #{m_id} não encontrado.", parse_mode=ParseMode.HTML)
            return
        await show_stats(message, m)

    async def show_stats(message: Message, m: MonitorRecord, *, edit: bool = False) -> None:
        stats = await db.get_monitor_stats(m.id)
        min_cents = stats.get("min_price_cents")
        avg_cents = stats.get("avg_price_cents")
        min_str = f"R$ {min_cents / 100:.2f}" if min_cents else "N/D"
        avg_str = f"R$ {avg_cents / 100:.2f}" if avg_cents else "N/D"
        last_raw = stats.get("last_seen_at")
        last_str = format_local_timestamp(last_raw, settings.timezone) if last_raw else "Nunca"
        lines = [
            f"📊 <b>ESTATÍSTICAS DO MONITOR #{m.id} ({html.escape(m.name)})</b>\n",
            f"📉 <b>Menor preço visto:</b> {min_str}",
            f"📈 <b>Preço médio:</b> {avg_str}",
            f"🔄 <b>Total de ofertas distintas:</b> {stats.get('total_offers', 0)}",
            f"⏰ <b>Última oferta vista:</b> {last_str}",
            "\n🏆 <b>Grupos que mais publicaram:</b>",
        ]

        top_sources = stats.get("top_sources", [])
        if top_sources:
            for s in top_sources:
                lines.append(
                    f"• {html.escape(s['chat_title'])}: {s['sightings']} vez(es)"
                )
        else:
            lines.append("<i>Nenhum registro até o momento.</i>")

        await show_view(
            message, "\n".join(lines), [[_action("‹ Voltar ao monitor", f"mon:open:{m.id}")]], edit=edit,
        )

    @dp.message(Command("sources"))
    async def cmd_sources(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return
        await show_sources(message)

    async def show_sources(message: Message, *, edit: bool = False) -> None:
        sources = await db.list_sources()
        if not sources:
            await show_view(
                message,
                "Nenhum canal/grupo cadastrado na allowlist.\n"
                "Use <code>/addsource &lt;chat_id&gt; &lt;Nome&gt;</code> para cadastrar.",
                [home_row], edit=edit,
            )
            return

        lines = ["📢 <b>FONTES MONITORADAS (ALLOWLIST):</b>\n"]
        for s in sources:
            status = "🟢" if s["is_active"] else "⏸️"
            lines.append(f"{status} <code>{s['chat_id']}</code> — {html.escape(s['title'])}")

        await show_view(message, "\n".join(lines), [home_row], edit=edit)

    @dp.message(Command("addsource"))
    async def cmd_addsource(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        text = (message.text or "").strip()
        parts = text.split(maxsplit=2)
        if len(parts) < 3:
            await message.answer(
                "Use: <code>/addsource &lt;chat_id&gt; &lt;Nome do Canal&gt;</code>\n"
                "Ex: <code>/addsource -10012345678 Promoções Hardware</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        try:
            chat_id = int(parts[1])
        except ValueError:
            await message.answer("chat_id inválido (deve ser número).", parse_mode=ParseMode.HTML)
            return

        title = parts[2].strip()
        await db.add_or_update_source(chat_id=chat_id, title=title, is_active=True)
        await message.answer(
            f"✅ Fonte adicionada à allowlist:\n<code>{chat_id}</code> — <b>{html.escape(title)}</b>",
            parse_mode=ParseMode.HTML,
        )

    @dp.message(Command("rmsource"))
    async def cmd_rmsource(message: Message) -> None:
        if not is_admin(message.from_user.id if message.from_user else None):
            return

        parts = (message.text or "").split()
        if len(parts) < 2:
            await message.answer("Use: <code>/rmsource &lt;chat_id&gt;</code>", parse_mode=ParseMode.HTML)
            return

        try:
            chat_id = int(parts[1])
        except ValueError:
            await message.answer("chat_id inválido.", parse_mode=ParseMode.HTML)
            return

        await db.add_or_update_source(chat_id=chat_id, title="", is_active=False)
        await message.answer(f"⏸️ Fonte {chat_id} desativada da allowlist.", parse_mode=ParseMode.HTML)

    @dp.message(Command("cancel"))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        if not can_use_menu(message, message.from_user.id if message.from_user else None):
            return
        active = await state.get_state()
        await state.clear()
        await show_menu(message, "Operação cancelada." if active else "Nenhuma operação em andamento.")

    @dp.message(_AddMonitor.name, F.text, ~F.text.startswith("/"))
    async def receive_monitor_name(message: Message, state: FSMContext) -> None:
        if not can_use_menu(message, message.from_user.id if message.from_user else None):
            return
        name = " ".join((message.text or "").split())
        if len(name) > 120 or not normalize_for_matching(name):
            await message.answer("Digite um nome de produto com até 120 caracteres.")
            return
        prompt = await message.answer(
            f"Qual o preço máximo para {name}?\n"
            "Digite um valor, como 2.500,00, ou escolha Sem limite de preço.",
            reply_markup=price_keyboard,
        )
        await state.set_data({"name": name, "prompt_id": prompt.message_id})
        await state.set_state(_AddMonitor.price)

    @dp.message(_AddMonitor.price, F.text, ~F.text.startswith("/"))
    @dp.message(_EditMonitor.price, F.text, ~F.text.startswith("/"))
    async def receive_monitor_price(message: Message, state: FSMContext) -> None:
        if not can_use_menu(message, message.from_user.id if message.from_user else None):
            return
        cents = _guided_price(message.text or "")
        if not cents:
            await message.answer(
                "Digite um preço maior que zero, como 2.500,00, ou escolha Sem limite de preço no botão acima."
            )
            return
        data = await state.get_data()
        if "monitor_id" in data:
            await save_price(message, state, data["monitor_id"], cents)
            return
        await save_monitor(message, state, data["name"], cents)

    async def save_price(
        message: Message, state: FSMContext, monitor_id: int, cents: Optional[int], *, edit: bool = False
    ) -> None:
        await db.update_monitor_filters(monitor_id, target_price_cents=cents, clear_target_price=cents is None)
        await state.clear()
        m = await db.get_monitor(monitor_id)
        if m:
            await show_monitor(message, m, edit=edit)
        else:
            await show_menu(message, "Monitor não encontrado.", edit=edit)

    # --- CALLBACKS ---

    @dp.callback_query(F.data.in_({
        "menu:add", "menu:list", "menu:home", "menu:sources", "menu:skip_price", "menu:cancel",
    }))
    async def callback_menu(query: CallbackQuery, state: FSMContext) -> None:
        message = query.message
        if not isinstance(message, Message) or not can_use_menu(message, query.from_user.id):
            await query.answer("Não autorizado.", show_alert=True)
            return
        if query.data == "menu:add":
            await query.answer()
            await begin_add(message, state)
        elif query.data in {"menu:list", "menu:home", "menu:sources"}:
            await query.answer()
            await state.clear()
            if query.data == "menu:list":
                await send_monitor_list(message, edit=True)
            elif query.data == "menu:sources":
                await show_sources(message, edit=True)
            else:
                await show_menu(message, edit=True)
        else:
            data = await state.get_data()
            if message.message_id != data.get("prompt_id"):
                await query.answer("Esse passo não está mais ativo.")
                return
            await query.answer()
            if query.data == "menu:cancel":
                await state.clear()
                m = await db.get_monitor(data["monitor_id"]) if "monitor_id" in data else None
                if m:
                    await show_monitor(message, m, edit=True)
                else:
                    await show_menu(message, "Operação cancelada.", edit=True)
            elif "monitor_id" in data:
                await save_price(message, state, data["monitor_id"], None, edit=True)
            else:
                await save_monitor(message, state, data["name"], None)

    @dp.callback_query(F.data.regexp(r"^mon:(open|page|stats|pause|resume|price):[0-9]+$"))
    async def callback_monitor(query: CallbackQuery, state: FSMContext) -> None:
        message = query.message
        if not isinstance(message, Message) or not can_use_menu(message, query.from_user.id):
            await query.answer("Não autorizado.", show_alert=True)
            return
        _, action, value = query.data.split(":")
        monitor_id = int(value)
        if action == "page":
            await query.answer()
            await state.clear()
            await send_monitor_list(message, monitor_id, edit=True)
            return
        m = await db.get_monitor(monitor_id)
        if m is None:
            await query.answer("Monitor não encontrado.", show_alert=True)
            return
        await query.answer()
        await state.clear()
        if action == "stats":
            await show_stats(message, m, edit=True)
        elif action == "price" and m.category != "coupon":
            prompt = await message.answer(
                f"Digite o novo preço máximo para {m.name} (ex.: 2.500,00) ou escolha Sem limite de preço.",
                reply_markup=price_keyboard,
            )
            await state.set_data({"monitor_id": m.id, "prompt_id": prompt.message_id})
            await state.set_state(_EditMonitor.price)
        else:
            if action in {"pause", "resume"}:
                m.is_active = action == "resume"
                if not await db.set_monitor_active(m.id, m.is_active):
                    await show_menu(message, "Monitor não encontrado.", edit=True)
                    return
            await show_monitor(message, m, edit=True)

    @dp.callback_query(F.data.regexp(r"^offer:monitor:[0-9]+$"))
    async def callback_offer_monitor(query: CallbackQuery) -> None:
        message = query.message
        if not isinstance(message, Message) or not can_use_menu(message, query.from_user.id):
            await query.answer("Não autorizado.", show_alert=True)
            return
        offer = await db.get_offer(int(query.data.rsplit(":", 1)[1]))
        m = await db.get_monitor(offer.monitor_id) if offer else None
        if not m:
            await query.answer("Monitor não encontrado.", show_alert=True)
            return
        await query.answer()
        await show_monitor(message, m)

    @dp.callback_query(F.data.startswith("ignore:"))
    async def callback_ignore_offer(query: CallbackQuery) -> None:
        message = query.message
        if not isinstance(message, Message) or not can_use_menu(message, query.from_user.id):
            await query.answer("Não autorizado.", show_alert=True)
            return

        offer_id_str = (query.data or "").split(":")[1]
        try:
            offer_id = int(offer_id_str)
        except ValueError:
            await query.answer("ID de oferta inválido.")
            return

        if not await db.mark_offer_ignored(offer_id):
            await query.answer("Oferta não encontrada.", show_alert=True)
            return
        await query.answer("Oferta marcada como ignorada.")
        if message.reply_markup:
            rows = []
            for row in message.reply_markup.inline_keyboard:
                kept = [button for button in row if button.callback_data != query.data]
                if kept:
                    rows.append(kept)
            try:
                await message.edit_reply_markup(
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in exc.message:
                    raise

    return bot, dp
