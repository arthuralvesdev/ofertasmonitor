"""Testes unitários para mecanismo de matching e filtros."""

from app.db import MonitorRecord
from app.matcher import contains_term, evaluate_monitor, find_matching_monitors
from app.text_utils import normalize_for_matching


def create_mock_monitor(
    id: int = 1,
    name: str = "SSD NVMe 2TB",
    target_price_cents: int = 70000,
    required_keywords: list = None,
    excluded_keywords: list = None,
    allowed_stores: list = None,
    allowed_sources: list = None,
    is_active: bool = True,
) -> MonitorRecord:
    return MonitorRecord(
        id=id,
        name=name,
        target_price_cents=target_price_cents,
        required_keywords=required_keywords or ["nvme", "2tb"],
        excluded_keywords=excluded_keywords or ["case", "adaptador", "usado"],
        allowed_stores=allowed_stores or [],
        allowed_sources=allowed_sources or [],
        category="Hardware",
        is_active=is_active,
        created_at="2026-09-02T10:00:00Z",
        updated_at="2026-09-02T10:00:00Z",
    )


def test_contains_term_boundaries():
    text = normalize_for_matching("SSD Kingston NVMe 2TB PCIe 4.0")
    assert contains_term("2tb", text) is True
    assert contains_term("nvme", text) is True
    assert contains_term("12tb", text) is False  # Não dá falso positivo por substring

    text_gpu = normalize_for_matching("Placa de Vídeo RTX 5070 12GB")
    assert contains_term("5070", text_gpu) is True
    assert contains_term("50700", text_gpu) is False


def test_evaluate_monitor_success():
    monitor = create_mock_monitor()
    raw = "🔥 SSD NVMe 2TB Kingston KC3000 R$ 649,00 Kabum"
    norm = normalize_for_matching(raw)

    decision = evaluate_monitor(
        monitor=monitor,
        raw_text=raw,
        normalized_text=norm,
        chat_id=-100123456,
        price_cents=64900,
        store="Kabum",
    )
    assert decision.matched is True
    assert "nvme" in decision.matched_terms
    assert "2tb" in decision.matched_terms


def test_evaluate_monitor_excluded_keyword_rejected():
    monitor = create_mock_monitor()

    # Contém 'case'
    raw1 = "Case gaveta externa para SSD NVMe 2TB por R$ 90"
    decision1 = evaluate_monitor(
        monitor, raw1, normalize_for_matching(raw1), -100123, 9000, "Shopee"
    )
    assert decision1.matched is False
    assert "Palavra ignorada detectada: 'case'" in decision1.reason

    # Contém 'usado'
    raw2 = "SSD NVMe 2TB seminovo usado ótimo estado R$ 500"
    decision2 = evaluate_monitor(
        monitor, raw2, normalize_for_matching(raw2), -100123, 50000, "Mercado Livre"
    )
    assert decision2.matched is False
    assert "usado" in decision2.reason


def test_evaluate_monitor_price_ceiling_rejected():
    monitor = create_mock_monitor(target_price_cents=70000)  # R$ 700
    raw = "SSD NVMe 2TB Samsung 990 Pro por R$ 899,00"
    decision = evaluate_monitor(
        monitor, raw, normalize_for_matching(raw), -100123, 89900, "Kabum"
    )
    assert decision.matched is False
    assert "acima do teto" in decision.reason


def test_evaluate_monitor_store_filtering():
    monitor = create_mock_monitor(allowed_stores=["Kabum", "Terabyte"])
    raw = "SSD NVMe 2TB por R$ 650"
    norm = normalize_for_matching(raw)

    # Loja Pichau não autorizada para este monitor
    decision = evaluate_monitor(monitor, raw, norm, -100123, 65000, "Pichau")
    assert decision.matched is False
    assert "não autorizada" in decision.reason

    # Loja Kabum autorizada
    decision_ok = evaluate_monitor(monitor, raw, norm, -100123, 65000, "Kabum")
    assert decision_ok.matched is True


def test_find_matching_monitors():
    m1 = create_mock_monitor(
        id=1, name="Ryzen 7 7800X3D", target_price_cents=250000, required_keywords=["7800x3d"]
    )
    m2 = create_mock_monitor(id=2, name="SSD NVMe 2TB", required_keywords=["nvme", "2tb"])

    msg = "🔥 Processador AMD Ryzen 7 7800 X3D por R$ 2.199 na Kabum"
    norm = normalize_for_matching(msg)

    matches = find_matching_monitors([m1, m2], msg, norm, -100123, 219900, "Kabum")
    assert len(matches) == 1
    assert matches[0].monitor.id == 1
