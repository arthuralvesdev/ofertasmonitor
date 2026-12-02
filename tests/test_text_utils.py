"""Testes unitários para utilitários de texto e URLs."""

from app.text_utils import (
    canonicalize_url,
    extract_urls,
    normalize_for_matching,
    strip_accents,
)


def test_strip_accents():
    assert strip_accents("Promoção Imperdível de Vídeo") == "Promocao Imperdivel de Video"
    assert strip_accents("ÁÉÍÓÚ çãõ") == "AEIOU cao"


def test_normalize_for_matching_tokens():
    # Variações do 7800X3D
    assert "7800x3d" in normalize_for_matching("Ryzen 7 7800X3D")
    assert "7800x3d" in normalize_for_matching("Ryzen 7 7800 X3D")
    assert "7800x3d" in normalize_for_matching("AMD 7800-X3D")

    # Variações de SSD NVMe 2TB
    norm_ssd = normalize_for_matching("SSD NVMe 2 TB Kingston")
    assert "ssd" in norm_ssd
    assert "nvme" in norm_ssd
    assert "2tb" in norm_ssd

    norm_ssd2 = normalize_for_matching("SSD NV-Me 2-TB")
    assert "nvme" in norm_ssd2
    assert "2tb" in norm_ssd2

    # Variações de polegadas e telas
    assert "27pol" in normalize_for_matching('Monitor OLED 27"')
    assert "27pol" in normalize_for_matching("Monitor OLED 27 pol")
    assert "27pol" in normalize_for_matching("Monitor OLED 27 polegadas")

    # Air Fryer
    assert "airfryer" in normalize_for_matching("Fritadeira Air Fryer Philips")
    assert "airfryer" in normalize_for_matching("Air-Fryer Mondial")


def test_extract_urls():
    text = (
        "🔥 Oferta imperdível no link: https://www.kabum.com.br/produto/12345/ryzen-7800x3d "
        "ou veja também http://amzn.to/abcde aproveite!"
    )
    urls = extract_urls(text)
    assert len(urls) == 2
    assert "https://www.kabum.com.br/produto/12345/ryzen-7800x3d" in urls
    assert "http://amzn.to/abcde" in urls


def test_canonicalize_url_tracking_removal():
    raw_url = (
        "https://www.kabum.com.br/produto/12345/ryzen-7800x3d"
        "?utm_source=telegram&utm_medium=canal&fbclid=AQwerty123&sku=9988#detalhes"
    )
    clean = canonicalize_url(raw_url)

    # Parâmetros de tracking e hash devem ser removidos
    assert "utm_source" not in clean
    assert "utm_medium" not in clean
    assert "fbclid" not in clean
    assert "#detalhes" not in clean

    # Parâmetro funcional deve ser preservado
    assert "sku=9988" in clean
    assert clean.startswith("https://www.kabum.com.br/produto/12345/ryzen-7800x3d")


def test_canonicalize_url_trailing_slash():
    url1 = "https://www.amazon.com.br/dp/B0CX234/"
    url2 = "https://www.amazon.com.br/dp/B0CX234"
    assert canonicalize_url(url1) == canonicalize_url(url2)
