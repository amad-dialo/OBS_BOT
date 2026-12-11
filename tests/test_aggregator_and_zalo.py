import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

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
from obs_r1.state_store import SQLiteStateStore
from obs_r1.validator import validate_and_triage
from obs_r1.zalo_intake import ZaloRawMessage, group_zalo_messages
from obs_r1.zalo_poller import ZaloPollerConfig, ZaloWebPoller, is_within_working_hours, parse_zalo_timestamp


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
        supplier_name="2004819 CTY TNHH HẢI SẢN ĐẠI DƯƠNG XANH",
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


def test_multipage_seal_only_on_last_page_maps_to_r2_schema():
    agg = PhieuAggregator()
    t0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    p1 = validate_and_triage(
        _make_raw(page_number=1, total_pages=2, has_seal=False, has_sig=False, ma_hang="10824109", raw_qty="8,450"),
        source_file="p1.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-1",
        received_at=t0,
        raw_model_response={"page": 1},
    )
    handoff1 = agg.add_page(p1)
    assert handoff1.status == R1Status.NEEDS_REVIEW
    assert handoff1.seal_status == SealStatus.PENDING_ALL_PAGES
    assert handoff1.received_pages == [1]
    assert handoff1.missing_pages == [2]
    assert R1ErrorCode.MULTIPAGE_PENDING in handoff1.review_reasons

    p2 = validate_and_triage(
        _make_raw(page_number=2, total_pages=2, has_seal=True, has_sig=True, ma_hang="10824204", raw_qty="6.200"),
        source_file="p2.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-2",
        received_at=t0 + timedelta(seconds=5),
        raw_model_response={"page": 2},
    )
    handoff2 = agg.add_page(p2)
    assert handoff2.phieu_no == "5209841720"
    assert handoff2.status == R1Status.EXTRACTED
    assert handoff2.seal_status == SealStatus.VERIFIED
    assert handoff2.has_seal is True
    assert handoff2.seal_po_no == "4204008914"
    assert handoff2.seal_date == date(2026, 12, 10)
    assert handoff2.seal_has_signature is True
    assert handoff2.caption_store_code == "8412"
    assert handoff2.caption_date == date(2026, 12, 10)
    assert handoff2.received_pages == [1, 2]
    assert handoff2.missing_pages == []
    assert handoff2.po_numbers == ["4204008914"]
    assert handoff2.delivery_note == "DN-111222"
    assert handoff2.image_path == "p1.jpg"
    assert handoff2.extraction == {"pages": {"1": {"page": 1}, "2": {"page": 2}}}
    assert [line.item_code for line in handoff2.lines] == ["10824109", "10824204"]
    assert [line.qty_received for line in handoff2.lines] == [Decimal("8450"), Decimal("6200")]
    assert handoff2.review_reasons == []


def test_multipage_complete_without_seal_on_any_page_flags_no_seal():
    agg = PhieuAggregator()
    p1 = validate_and_triage(
        _make_raw(page_number=1, total_pages=2, has_seal=False, has_sig=False),
        source_file="p1.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
    )
    p2 = validate_and_triage(
        _make_raw(page_number=2, total_pages=2, has_seal=False, has_sig=False, ma_hang="10824115", raw_qty="12,000"),
        source_file="p2.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
    )
    agg.add_page(p1)
    handoff = agg.add_page(p2)
    assert handoff.status == R1Status.NEEDS_REVIEW
    assert handoff.seal_status == SealStatus.MISSING_SEAL
    assert handoff.has_seal is False
    assert R1ErrorCode.FLAG_NO_SEAL in handoff.review_reasons


def test_retake_and_late_resend_upgrade_phieu_and_persist_in_sqlite(tmp_path: Path):
    db_path = tmp_path / "state.db"
    store1 = SQLiteStateStore(db_path)
    agg1 = PhieuAggregator(state_store=store1)
    t0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    # Page 1 saved before simulated restart
    unsealed = validate_and_triage(
        _make_raw(page_number=1, total_pages=1, has_seal=False, has_sig=False),
        source_file="first_try_unsealed.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-10",
        received_at=t0,
    )
    h1 = agg1.add_page(unsealed)
    assert h1.status == R1Status.NEEDS_REVIEW
    assert R1ErrorCode.FLAG_NO_SEAL in h1.review_reasons
    assert h1.revision == 1

    # Simulate process restart with fresh SQLiteStateStore + PhieuAggregator
    store2 = SQLiteStateStore(db_path)
    agg2 = PhieuAggregator(state_store=store2)
    assert agg2.get("5209841720") is not None

    sealed = validate_and_triage(
        _make_raw(page_number=1, total_pages=1, has_seal=True, has_sig=True),
        source_file="resent_sealed.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
        zalo_message_id="msg-11",
        received_at=t0 + timedelta(minutes=20),
    )
    h2 = agg2.add_page(sealed)
    assert h2.status == R1Status.EXTRACTED
    assert h2.seal_status == SealStatus.VERIFIED
    assert h2.revision == 2
    assert h2.page_files == ["resent_sealed.jpg"]


def test_zalo_album_and_detached_caption_grouping():
    t0 = datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc)
    messages = [
        ZaloRawMessage(
            message_id="m1",
            sender_id="driver_a",
            timestamp=t0,
            text="8412-10/12",
            image_paths=["a1.jpg", "a2.jpg"],
        ),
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
    assert items[0].caption == "8412-10/12"
    assert items[1].caption == "8412-10/12"
    assert items[2].caption == "8501-10/12"
    assert items[3].caption is None


def test_parse_zalo_timestamp_formats():
    ref = date(2026, 12, 10)
    ict = timezone(timedelta(hours=7))

    # Epoch ms (2026-12-10 08:42:00+07:00)
    expected_dt = datetime(2026, 12, 10, 8, 42, tzinfo=ict)
    epoch_ms = str(int(expected_dt.timestamp() * 1000))
    assert parse_zalo_timestamp(epoch_ms) == expected_dt

    # HH:MM
    assert parse_zalo_timestamp("08:42", reference_date=ref) == datetime(2026, 12, 10, 8, 42, tzinfo=ict)
    # Yesterday
    assert parse_zalo_timestamp("Hôm qua 17:15", reference_date=ref) == datetime(2026, 12, 9, 17, 15, tzinfo=ict)
    # DD/MM HH:MM
    assert parse_zalo_timestamp("10/12 08:42", reference_date=ref) == datetime(2026, 12, 10, 8, 42, tzinfo=ict)


def test_zalo_poller_persists_seen_and_survives_poll_errors(tmp_path: Path, monkeypatch):
    cfg = ZaloPollerConfig(
        state_db_path=tmp_path / "poller.db",
        download_dir=tmp_path / "dl",
        user_data_dir=tmp_path / "profile",
    )
    store = SQLiteStateStore(cfg.state_db_path)
    store.mark_seen("already-seen-1", sender_id="u1")

    errors_seen: list[int] = []
    poller = ZaloWebPoller(
        config=cfg,
        state_store=store,
        on_poll_error=lambda exc, count: _append_async(errors_seen, count),
    )
    assert "already-seen-1" in poller.seen_message_ids

    # Force working hours True and make poll_once fail once then succeed
    monkeypatch.setattr("obs_r1.zalo_poller.is_within_working_hours", lambda **kwargs: True)
    calls = {"n": 0}

    async def flaky_poll():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Transient network drop")
        return []

    poller.poll_once = flaky_poll  # type: ignore[method-assign]
    sleeps: list[float] = []

    async def fake_sleep(sec: float):
        sleeps.append(sec)

    async def noop_handler(msgs):
        return None

    asyncio.run(poller.run_forever(noop_handler, max_iterations=2, sleep_fn=fake_sleep))
    assert calls["n"] == 2
    assert errors_seen == [1]
    assert sleeps == [30.0]


async def _append_async(target: list[int], val: int) -> None:
    target.append(val)


def test_working_hours_schedule_ict():
    ict = timezone(timedelta(hours=7))
    assert is_within_working_hours(datetime(2026, 12, 10, 6, 0, tzinfo=ict)) is True
    assert is_within_working_hours(datetime(2026, 12, 10, 19, 59, tzinfo=ict)) is True
    assert is_within_working_hours(datetime(2026, 12, 10, 5, 59, tzinfo=ict)) is False
    assert is_within_working_hours(datetime(2026, 12, 10, 20, 0, tzinfo=ict)) is False


def test_poller_config_cdp_and_auto_sync():
    cfg = ZaloPollerConfig(
        group_name="OBS Test",
        cdp_url="http://127.0.0.1:9222",
        auto_click_sync=True,
    )
    assert cfg.cdp_url == "http://127.0.0.1:9222"
    assert cfg.auto_click_sync is True
    assert cfg.group_name == "OBS Test"


def test_export_messages_to_inbox(tmp_path: Path):
    import json
    import sys

    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    sys.path.insert(0, str(scripts_dir))
    from run_zalo_live import export_messages_to_inbox

    src_img = tmp_path / "photo1.jpg"
    src_img.write_bytes(b"fake-jpg-bytes")
    inbox = tmp_path / "inbox"

    msg = ZaloRawMessage(
        message_id="bb_msg_id_12345",
        sender_id="u1",
        sender_name="Driver A",
        timestamp=datetime(2026, 12, 10, 8, 30, tzinfo=timezone(timedelta(hours=7))),
        text="8412-10/12",
        image_paths=[str(src_img)],
    )
    written = export_messages_to_inbox([msg], inbox)
    assert len(written) == 1
    assert (inbox / "photo1.jpg").read_bytes() == b"fake-jpg-bytes"
    data = json.loads(written[0].read_text(encoding="utf-8"))
    assert data["id"] == "bb_msg_id_12345"
    assert data["text"] == "8412-10/12"
    assert data["images"] == ["photo1.jpg"]


def test_group_zalo_messages_mixed_naive_and_aware_timestamps():
    items = group_zalo_messages(
        [
            ZaloRawMessage(
                message_id="m_naive",
                sender_id="u1",
                timestamp=datetime(2026, 12, 10, 8, 0, 0),
                text="8412-10/12",
                image_paths=["naive.png"],
            ),
            ZaloRawMessage(
                message_id="m_aware",
                sender_id="u2",
                timestamp=datetime(2026, 12, 10, 8, 5, 0, tzinfo=timezone(timedelta(hours=7))),
                text=None,
                image_paths=["aware.jpg"],
            ),
        ]
    )
    assert [i.message_id for i in items] == ["m_naive", "m_aware"]


def test_aggregator_handles_mixed_naive_and_aware_received_at():
    agg = PhieuAggregator()
    p1 = validate_and_triage(
        _make_raw(),
        source_file="naive.png",
        provider="mock",
        model="truth-json",
        zalo_caption="8412-10/12",
        received_at=datetime(2026, 12, 10, 8, 0, 0),
    )
    p2 = validate_and_triage(
        _make_raw(),
        source_file="aware.jpg",
        provider="gemini",
        model="gemini-3.5-flash-lite",
        zalo_caption="8412-10/12",
        received_at=datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone(timedelta(hours=7))),
    )
    agg.add_page(p1)
    h = agg.add_page(p2)
    assert h.revision == 2
    assert h.image_path == "aware.jpg"


def test_acquire_profile_lock_serializes_concurrent_callers(tmp_path: Path):
    import asyncio
    from obs_r1.zalo_poller import acquire_profile_lock

    profile_dir = tmp_path / ".zalo_profile"
    events: list[str] = []

    async def worker(name: str, delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
        async with acquire_profile_lock(profile_dir, timeout_seconds=5.0, poll_interval=0.05):
            events.append(f"enter:{name}")
            await asyncio.sleep(0.2)
            events.append(f"exit:{name}")

    async def runner() -> None:
        await asyncio.gather(worker("A", 0.0), worker("B", 0.05))

    asyncio.run(runner())
    assert events in (
        ["enter:A", "exit:A", "enter:B", "exit:B"],
        ["enter:B", "exit:B", "enter:A", "exit:A"],
    )


def test_group_name_matching_is_exact():
    from obs_r1.zalo_poller import group_title_matches, group_trailer_matches

    assert group_title_matches("OBS Test\n3 thành viên", "OBS Test")
    assert group_title_matches("OBS  Test", "OBS Test")
    assert not group_title_matches("OBS Test cũ", "OBS Test")
    assert not group_title_matches("Khách – OBS Test", "OBS Test")
    assert group_trailer_matches("Nhập @, tin nhắn tới OBS Test", "OBS Test")
    assert not group_trailer_matches("Nhập @, tin nhắn tới OBS Test cũ", "OBS Test")
    assert not group_trailer_matches("Nhập @, tin nhắn tới Khách – OBS Test", "OBS Test")
    assert group_title_matches("OBS Test\nẢnh · 10:42", "OBS Test")
    assert not group_title_matches("OBS Test cũ\nẢnh · 10:42", "OBS Test")
