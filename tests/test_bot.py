"""Testes unitários para utilitários e formatações do Bot."""

from app.bot import build_deal_keyboard, format_deal_message


def test_build_deal_keyboard():
    # Com URL válida
    kb_with_url = build_deal_keyboard("https://kabum.com.br/produto/123", 10)
    assert len(kb_with_url.inline_keyboard) == 3
    assert kb_with_url.inline_keyboard[0][0].text == "🛒 ABRIR OFERTA"
    assert kb_with_url.inline_keyboard[0][0].url == "https://kabum.com.br/produto/123"
    assert kb_with_url.inline_keyboard[1][0].callback_data == "ignore:10"
    assert kb_with_url.inline_keyboard[2][0].callback_data == "offer:monitor:10"

    # Sem URL, as ações do alerta continuam disponíveis
    kb_no_url = build_deal_keyboard(None, 10)
    assert len(kb_no_url.inline_keyboard) == 2
    assert kb_no_url.inline_keyboard[0][0].callback_data == "ignore:10"


def test_format_deal_message_escaping_and_fields():
    html_msg = format_deal_message(
        title='Monitor Gamer 27" <OLED>',
        price_cents=219990,
        normal_price_cents=250000,
        store="Kabum & Cia",
        coupon="PROMO<100>",
        chat_title="Grupo de Ofertas & Promos",
        seen_at="2026-09-02T14:30:00Z",
        is_price_drop=False,
    )

    # Verifica se os caracteres especiais foram escapados para segurança no Telegram
    assert "&lt;OLED&gt;" in html_msg
    assert "Kabum &amp; Cia" in html_msg
    assert "PROMO&lt;100&gt;" in html_msg
    assert "Grupo de Ofertas &amp; Promos" in html_msg

    assert "OFERTA ENCONTRADA" in html_msg
    assert "2.199,90" in html_msg
    assert "2.500,00" in html_msg


def test_format_deal_message_price_drop():
    html_msg = format_deal_message(
        title="RTX 5070",
        price_cents=399900,
        normal_price_cents=450000,
        store="Amazon",
        coupon=None,
        chat_title="Grupo A",
        seen_at="2026-09-02T15:00:00Z",
        is_price_drop=True,
    )
    assert "QUEDA DE PREÇO DETECTADA!" in html_msg
    assert "3.999,00" in html_msg
