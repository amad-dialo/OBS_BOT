from datetime import date
from decimal import Decimal

from obs_r1.schemas import (
    DocumentType,
    LineItemRaw,
    PhieuExtractionRaw,
    R1ErrorCode,
    R1Status,
    SealExtraction,
    SealStatus,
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


def test_parse_vn_quantity_thousands_and_decimals():
    # FreshMart+ uses ',' as thousands separator: 8,450 -> 8450
    assert parse_vn_quantity("8,450") == Decimal("8450")
    assert parse_vn_quantity("12,000") == Decimal("12000")
    assert parse_vn_quantity("6,200") == Decimal("6200")
    assert parse_vn_quantity("1,250,000") == Decimal("1250000")
    assert parse_vn_quantity("1,250.50") == Decimal("1250.50")
    assert parse_vn_quantity("1.250,50") == Decimal("1250.50")
    assert parse_vn_quantity("8,5") == Decimal("8.5")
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
    assert result.status == R1Status.READY_FOR_R2
    assert result.seal_status == SealStatus.VERIFIED
    assert result.dedup_key == "5209841720:p1"
    assert result.po_numbers == ["4204008914"]
    assert result.delivery_note == "0000004204008914"
    assert [i.quantity for i in result.line_items] == [
        Decimal("8450"),
        Decimal("12000"),
        Decimal("6200"),
    ]
    assert result.issues == []


def test_delivery_note_different_from_po_is_never_merged_into_po_numbers():
    raw = _sample_valid_raw()
    raw.so_don_hang = "4204008914"
    raw.delivery_note = "DN-99887766"
    result = validate_and_triage(raw, "dn_diff.pdf", "gemini", "gemini-2.5-flash", "8412-10/12")
    assert result.po_numbers == ["4204008914"]
    assert result.delivery_note == "DN-99887766"
    assert "99887766" not in result.po_numbers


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
    assert result.status == R1Status.FLAG_NO_SEAL


def test_stamp_without_signature_flags_obs():
    raw = _sample_valid_raw()
    assert raw.seal is not None
    raw.seal.has_handwritten_signature = False
    result = validate_and_triage(raw, "no_sig.jpg", "gemini", "gemini-2.5-flash", "8412-10/12")
    assert result.seal_status == SealStatus.INCOMPLETE_SEAL
    assert result.status == R1Status.FLAG_NO_SEAL


def test_non_document_chatter_is_ignored():
    raw = PhieuExtractionRaw(
        document_type=DocumentType.NON_DOCUMENT,
        is_blurry_or_cropped=False,
        overall_confidence=0.99,
    )
    result = validate_and_triage(raw, "truck_photo.jpg", "gemini", "gemini-2.5-flash")
    assert result.status == R1Status.IGNORED
    assert result.issues[0].code == R1ErrorCode.NON_PHIEU_IGNORED


def test_other_document_routes_to_human_triage():
    raw = PhieuExtractionRaw(
        document_type=DocumentType.OTHER_DOCUMENT,
        is_blurry_or_cropped=False,
        overall_confidence=0.95,
        notes="Phiếu trả hàng / hoá đơn VAT",
    )
    result = validate_and_triage(raw, "return_slip.jpg", "gemini", "gemini-2.5-flash")
    assert result.status == R1Status.NEEDS_HUMAN_TRIAGE
    assert result.issues[0].code == R1ErrorCode.OTHER_DOCUMENT_FOR_REVIEW


def test_missing_caption_still_accepts_valid_phieu():
    result = validate_and_triage(
        raw=_sample_valid_raw(),
        source_file="no_caption.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption=None,
    )
    assert result.status == R1Status.READY_FOR_R2
    assert any(i.code == R1ErrorCode.CAPTION_MISSING_OR_UNPARSED for i in result.issues)


def test_multipage_page1_without_seal_defers_to_pending_pages():
    raw = _sample_valid_raw()
    raw.page_number = 1
    raw.total_pages = 2
    raw.seal = SealExtraction(
        has_seal=False,
        stamp_text_matched=False,
        has_handwritten_signature=False,
        seal_confidence=0.95,
    )
    result = validate_and_triage(raw, "page1.jpg", "gemini", "gemini-2.5-flash", "8412-10/12")
    assert result.seal_status == SealStatus.PENDING_ALL_PAGES
    assert result.status == R1Status.PENDING_PAGES
    assert any(i.code == R1ErrorCode.MULTIPAGE_PENDING for i in result.issues)
