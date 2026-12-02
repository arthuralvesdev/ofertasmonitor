"""Testes unitários para extração de preços, cupons e identificação de lojas."""

from app.price_parser import (
    extract_coupon,
    extract_price_details,
    identify_store,
    parse_brl_to_cents,
    parse_message_details,
)


def test_parse_brl_to_cents():
    assert parse_brl_to_cents("2.199,00") == 219900
    assert parse_brl_to_cents("2.199") == 219900
    assert parse_brl_to_cents("699,90") == 69990
    assert parse_brl_to_cents("699") == 69900
    assert parse_brl_to_cents("1.250,50") == 125050
    assert parse_brl_to_cents("R$ 700") == 70000
    assert parse_brl_to_cents("invalido") is None


def test_extract_coupon():
    assert extract_coupon("🔥 Use o Cupom: PROMO100 no checkout") == "PROMO100"
    assert extract_coupon("Com o cupom 10OFF sai mais barato") == "10OFF"
    assert extract_coupon("Código: HARDWARE15") == "HARDWARE15"
    assert extract_coupon("Pagamento via PIX com frete grátis") is None


def test_identify_store_from_url():
    assert identify_store("", ["https://www.kabum.com.br/produto/123"]) == "Kabum"
    assert identify_store("", ["https://amzn.to/3xyz"]) == "Amazon"
    assert identify_store("", ["https://www.terabyteshop.com.br/item/54"]) == "Terabyte"
    assert identify_store("", ["https://www.pichau.com.br/hardware/gpu"]) == "Pichau"
    assert identify_store("", ["https://produto.mercadolivre.com.br/MLB-123"]) == "Mercado Livre"


def test_identify_store_from_text_fallback():
    assert identify_store("Placa de vídeo na Pichau em promoção", []) == "Pichau"
    assert identify_store("Processador KaBum com frete grátis", []) == "Kabum"
    assert identify_store("Oferta no Mercado Livre oficial", []) == "Mercado Livre"


def test_extract_price_de_por():
    text = "🔥 Ryzen 7 7800X3D de R$ 2.499 por R$ 2.199,00 à vista"
    price, normal, is_inst = extract_price_details(text)
    assert price == 219900
    assert normal == 249900
    assert is_inst is False


def test_extract_price_installment_guard():
    # Mensagem onde o único valor citado é a parcela
    text = "Placa RTX 5070 em 10x de R$ 399,00 sem juros"
    price, normal, is_inst = extract_price_details(text)
    assert is_inst is True
    # O total calculado é 10 * 399 = 3.990,00 e NÃO 399,00!
    assert price == 399000

    # Mensagem com preço à vista e também opção de parcelamento
    text2 = "SSD NVMe 2TB R$ 699 à vista ou em 10x de R$ 79,90"
    price2, normal2, is_inst2 = extract_price_details(text2)
    assert is_inst2 is False
    assert price2 == 69900  # Não pegou a parcela de R$ 79,90 como preço da oferta!


def test_parse_message_details_complete():
    text = (
        "🔥 Ryzen 7 7800X3D\n"
        "R$ 2.199\n"
        "Kabum\n"
        "Cupom: PROMO100\n"
        "https://www.kabum.com.br/produto/123"
    )
    details = parse_message_details(text, ["https://www.kabum.com.br/produto/123"])
    assert details.price_cents == 219900
    assert details.coupon == "PROMO100"
    assert details.store == "Kabum"
