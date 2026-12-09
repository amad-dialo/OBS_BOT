from datetime import date
from decimal import Decimal

from obs_r1.schemas import (
    DocumentType,
    LineItemRaw,
    PhieuExtractionRaw,
    SealExtraction,
    SealStatus,
    TriageAction,
)
from obs_r1.validator import parse_vn_quantity, parse_zalo_caption, validate_and_triage


def _sample_valid_raw() -> PhieuExtractionRaw:
    """Matches the FreshMart+ sample Phiếu Nhập Kho (Số Phiếu 5209841720)."""
    return PhieuExtractionRaw(
        document_type=DocumentType.PHIEU_NHAP_KHO,
        is_blurry_or_cropped=False,
        overall_confidence=0.97,
        so_phieu="5209841720",
        ngay_thuc_hien=date(2026, 12, 10),
        so_don_hang="4204008914",
        delivery_note="0000004204008914",
        store_code="8412",
        store_name="8412 FM+ HBT 142 Nguyễn Du",
        store_email="kho.8412@freshmart.vn",
        nhom_mua_hang="101 T.P tươi sống CB",
        supplier_name="2004819 CTY TNHH HẢI SẢN ĐẠI DƯƠNG XANH",
        page_number=1,
        total_pages=1,
        line_items=[
            LineItemRaw(
                stt=10,
                ma_hang="10824109",
                ten_hang="Cá Hồi Nauy Fillet Tươi 2-3kg/miếng",
                raw_quantity="8,450",
                uom="KILOGRAM",
            ),
            LineItemRaw(
                stt=20,
                ma_hang="10824115",
                ten_hang="Cá Thu Phấn Cắt Khúc Khay 500g",
                raw_quantity="12,000",
                uom="KHAY",
            ),
            LineItemRaw(
                stt=30,
                ma_hang="10824204",
                ten_hang="Tôm Sú Tươi Size 25-30 con/kg",
                raw_quantity="6,200",
                uom="KILOGRAM",
            ),
        ],
        seal=SealExtraction(
            has_seal=True,
            stamp_text_matched=True,
            stamp_store="FM+ HBT 142 NGUYỄN DU",
            stamp_po_number="4204008914",
            stamp_date=date(2026, 12, 10),
            has_handwritten_signature=True,
            seal_confidence=0.96,
        ),
    )


def test_parse_zalo_caption_variants():
    c1 = parse_zalo_caption("8412-10/12", reference_year=2026)
    assert c1.parse_success is True
    assert c1.store_code == "8412"
    assert c1.delivery_date == date(2026, 12, 10)

    c2 = parse_zalo_caption("8412 10.12.2026")
    assert c2.parse_success is True
    assert c2.delivery_date == date(2026, 12, 10)

    c3 = parse_zalo_caption(None)
    assert c3.parse_success is False


def test_parse_vn_quantity():
    assert parse_vn_quantity("8,450") == Decimal("8.450")
    assert parse_vn_quantity("12,000") == Decimal("12.000")
    assert parse_vn_quantity("1.250,500") == Decimal("1250.500")
    assert parse_vn_quantity("6.2") == Decimal("6.2")
    assert parse_vn_quantity("abc") is None


def test_happy_path_sample_phieu():
    result = validate_and_triage(
        raw=_sample_valid_raw(),
        source_file="sample_phieu.pdf",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
    )
    assert result.triage_action == TriageAction.ACCEPT
    assert result.seal_status == SealStatus.VERIFIED
    assert result.dedup_key == "5209841720:p1"
    assert result.po_numbers == ["4204008914"]
    assert [i.quantity for i in result.line_items] == [
        Decimal("8.450"),
        Decimal("12.000"),
        Decimal("6.200"),
    ]
    assert result.issues == []


def test_missing_seal_flags_obs():
    raw = _sample_valid_raw()
    raw.seal = SealExtraction(
        has_seal=False,
        stamp_text_matched=False,
        has_handwritten_signature=False,
        seal_confidence=0.95,
    )
    result = validate_and_triage(raw, "no_seal.jpg", "gemini", "gemini-2.5-flash", "8412-10/12")
    assert result.seal_status == SealStatus.MISSING_SEAL
    assert result.triage_action == TriageAction.FLAG_NO_SEAL


def test_stamp_without_signature_flags_obs():
    raw = _sample_valid_raw()
    assert raw.seal is not None
    raw.seal.has_handwritten_signature = False
    result = validate_and_triage(raw, "no_sig.jpg", "gemini", "gemini-2.5-flash", "8412-10/12")
    assert result.seal_status == SealStatus.INCOMPLETE_SEAL
    assert result.triage_action == TriageAction.FLAG_NO_SEAL


def test_non_document_chatter_is_ignored():
    raw = PhieuExtractionRaw(
        document_type=DocumentType.NON_DOCUMENT,
        is_blurry_or_cropped=False,
        overall_confidence=0.99,
    )
    result = validate_and_triage(raw, "truck_photo.jpg", "gemini", "gemini-2.5-flash")
    assert result.triage_action == TriageAction.IGNORE


def test_missing_caption_still_accepts_valid_phieu():
    result = validate_and_triage(
        raw=_sample_valid_raw(),
        source_file="no_caption.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption=None,
    )
    assert result.triage_action == TriageAction.ACCEPT
    assert any(i.code == "CAPTION_MISSING_OR_UNPARSED" for i in result.issues)


def test_multipage_phieu_emits_info_and_distinct_dedup_key():
    raw = _sample_valid_raw()
    raw.page_number = 2
    raw.total_pages = 2
    result = validate_and_triage(raw, "page2.jpg", "gemini", "gemini-2.5-flash", "8412-10/12")
    assert result.dedup_key == "5209841720:p2"
    assert any(i.code == "MULTIPAGE_PHIEU" for i in result.issues)
