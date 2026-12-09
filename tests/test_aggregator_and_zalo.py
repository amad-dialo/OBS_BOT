from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from obs_r1.aggregator import PhieuAggregator
from obs_r1.schemas import (
    DocumentType,
    LineItemRaw,
    PhieuExtractionRaw,
    R1ErrorCode,
    R1Status,
    SealExtraction,
    SealStatus,
)
from obs_r1.validator import validate_and_triage
from obs_r1.zalo_intake import ZaloRawMessage, group_zalo_messages
from obs_r1.zalo_poller import is_within_working_hours


def _make_raw(
    *,
    so_phieu: str = "5209841720",
    page_number: int = 1,
    total_pages: int = 1,
    has_seal: bool = True,
    has_sig: bool = True,
    blurry: bool = False,
    ma_hang: str = "10824109",
    raw_qty: str = "8,450",
    delivery_note: str = "DN-111222",
) -> PhieuExtractionRaw:
    return PhieuExtractionRaw(
        document_type=DocumentType.UNREADABLE if blurry else DocumentType.PHIEU_NHAP_KHO,
        is_blurry_or_cropped=blurry,
        overall_confidence=0.40 if blurry else 0.96,
        so_phieu=None if blurry else so_phieu,
        ngay_thuc_hien=date(2026, 12, 10),
        so_don_hang="4204008914",
        delivery_note=delivery_note,
        store_code="8412",
        store_name="8412 FM+ HBT 142 Nguyễn Du",
        store_email="kho.8412@freshmart.vn",
        page_number=page_number,
        total_pages=total_pages,
        line_items=[]
        if blurry
        else [
            LineItemRaw(
                stt=page_number * 10,
                ma_hang=ma_hang,
                ten_hang=f"Item {ma_hang}",
                raw_quantity=raw_qty,
                uom="KILOGRAM",
            )
        ],
        seal=SealExtraction(
            has_seal=has_seal,
            stamp_text_matched=has_seal,
            stamp_store="FM+ HBT 142 NGUYỄN DU" if has_seal else None,
            stamp_po_number="4204008914" if has_seal else None,
            stamp_date=date(2026, 12, 10) if has_seal else None,
            has_handwritten_signature=has_sig,
            seal_confidence=0.95,
        ),
    )


def test_multipage_seal_only_on_last_page_becomes_ready_for_r2():
    agg = PhieuAggregator()
    t0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    p1 = validate_and_triage(
        _make_raw(page_number=1, total_pages=2, has_seal=False, has_sig=False, ma_hang="10824109", raw_qty="8,450"),
        source_file="p1.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-1",
        received_at=t0,
    )
    handoff1 = agg.add_page(p1)
    assert handoff1.status == R1Status.PENDING_PAGES
    assert handoff1.seal_status == SealStatus.PENDING_ALL_PAGES
    assert handoff1.received_pages == [1]
    assert handoff1.missing_pages == [2]

    p2 = validate_and_triage(
        _make_raw(page_number=2, total_pages=2, has_seal=True, has_sig=True, ma_hang="10824204", raw_qty="6,200"),
        source_file="p2.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-2",
        received_at=t0 + timedelta(seconds=5),
    )
    handoff2 = agg.add_page(p2)
    assert handoff2.status == R1Status.READY_FOR_R2
    assert handoff2.seal_status == SealStatus.VERIFIED
    assert handoff2.received_pages == [1, 2]
    assert handoff2.missing_pages == []
    assert handoff2.po_numbers == ["4204008914"]
    assert handoff2.delivery_note == "DN-111222"
    assert [item.sku for item in handoff2.line_items] == ["10824109", "10824204"]
    assert [item.quantity for item in handoff2.line_items] == [Decimal("8450"), Decimal("6200")]
    assert R1ErrorCode.SEAL_MISSING not in handoff2.error_codes
    assert R1ErrorCode.MULTIPAGE_PENDING not in handoff2.error_codes


def test_multipage_complete_without_seal_on_any_page_flags_no_seal():
    agg = PhieuAggregator()
    p1 = validate_and_triage(
        _make_raw(page_number=1, total_pages=2, has_seal=False, has_sig=False),
        source_file="p1.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
    )
    p2 = validate_and_triage(
        _make_raw(page_number=2, total_pages=2, has_seal=False, has_sig=False, ma_hang="10824115", raw_qty="12,000"),
        source_file="p2.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
    )
    agg.add_page(p1)
    handoff = agg.add_page(p2)
    assert handoff.status == R1Status.FLAG_NO_SEAL
    assert handoff.seal_status == SealStatus.MISSING_SEAL
    assert R1ErrorCode.SEAL_MISSING in handoff.error_codes


def test_retake_and_late_resend_upgrade_phieu():
    agg = PhieuAggregator()
    t0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    # Initial unsealed photo sent by driver
    unsealed = validate_and_triage(
        _make_raw(page_number=1, total_pages=1, has_seal=False, has_sig=False),
        source_file="first_try_unsealed.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-10",
        received_at=t0,
    )
    h1 = agg.add_page(unsealed)
    assert h1.status == R1Status.FLAG_NO_SEAL
    assert h1.revision == 1

    # Driver gets it sealed and re-sends 20 minutes later
    sealed = validate_and_triage(
        _make_raw(page_number=1, total_pages=1, has_seal=True, has_sig=True),
        source_file="resent_sealed.jpg",
        provider="gemini",
        model="gemini-2.5-flash",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-11",
        received_at=t0 + timedelta(minutes=20),
    )
    h2 = agg.add_page(sealed)
    assert h2.status == R1Status.READY_FOR_R2
    assert h2.seal_status == SealStatus.VERIFIED
    assert h2.revision == 2
    assert h2.page_files == ["resent_sealed.jpg"]


def test_zalo_album_and_detached_caption_grouping():
    t0 = datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc)
    messages = [
        # Album of 2 images with inline caption
        ZaloRawMessage(
            message_id="m1",
            sender_id="driver_a",
            timestamp=t0,
            text="8412-10/12",
            image_paths=["a1.jpg", "a2.jpg"],
        ),
        # Captionless photo from driver_b followed 30s later by separate caption message
        ZaloRawMessage(
            message_id="m2",
            sender_id="driver_b",
            timestamp=t0 + timedelta(seconds=60),
            text=None,
            image_paths=["b1.jpg"],
        ),
        ZaloRawMessage(
            message_id="m3",
            sender_id="driver_b",
            timestamp=t0 + timedelta(seconds=90),
            text="8501-10/12",
            image_paths=[],
        ),
        # Captionless photo from driver_c must NOT steal driver_b's caption
        ZaloRawMessage(
            message_id="m4",
            sender_id="driver_c",
            timestamp=t0 + timedelta(seconds=95),
            text=None,
            image_paths=["c1.jpg"],
        ),
    ]

    items = group_zalo_messages(messages, caption_window_seconds=120)
    assert len(items) == 4

    assert items[0].image_path == "a1.jpg"
    assert items[0].caption == "8412-10/12"
    assert (items[0].album_index, items[0].album_size) == (1, 2)

    assert items[1].image_path == "a2.jpg"
    assert items[1].caption == "8412-10/12"
    assert (items[1].album_index, items[1].album_size) == (2, 2)

    assert items[2].image_path == "b1.jpg"
    assert items[2].caption == "8501-10/12"

    assert items[3].image_path == "c1.jpg"
    assert items[3].caption is None


def test_working_hours_schedule_ict():
    ict = timezone(timedelta(hours=7))
    assert is_within_working_hours(datetime(2026, 12, 10, 6, 0, tzinfo=ict)) is True
    assert is_within_working_hours(datetime(2026, 12, 10, 19, 59, tzinfo=ict)) is True
    assert is_within_working_hours(datetime(2026, 12, 10, 5, 59, tzinfo=ict)) is False
    assert is_within_working_hours(datetime(2026, 12, 10, 20, 0, tzinfo=ict)) is False
