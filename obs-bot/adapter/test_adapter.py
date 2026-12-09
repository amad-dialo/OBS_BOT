"""Test adapter bằng kết quả do CHÍNH CODE R1 (repo OBS_BOT) sinh ra -> chắc chắn khớp hợp đồng.
Chạy:  R1_SRC=path/to/OBS_BOT/src python adapter/test_adapter.py
"""
import copy
import os
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

_LOCAL_R1_SRC = Path(__file__).resolve().parents[2] / "src"
_DEFAULT_R1_SRC = _LOCAL_R1_SRC if (_LOCAL_R1_SRC / "obs_r1").exists() else Path.home() / "amad-dialo/obs_bot/src"

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, os.environ.get("R1_SRC", str(_DEFAULT_R1_SRC)))
from obs_r1 import validator as r1v  # noqa: E402
from obs_r1.schemas import DocumentType, LineItemRaw, PhieuExtractionRaw, SealExtraction  # noqa: E402
from r1_adapter import Page, assemble, page_status, parse_qty  # noqa: E402

LINES = [("10", "10824109", "Cá Hồi Nauy Fillet", "8,450", "KILOGRAM"),
         ("20", "10824115", "Cá Thu Phấn Khay 500g", "12,000", "KHAY"),
         ("30", "10824204", "Tôm Sú 25-30", "6,200", "KILOGRAM")]
SEAL = SealExtraction(has_seal=True, stamp_text_matched=True, stamp_store="FM+ HBT 142 NGUYỄN DU",
                      stamp_po_number="4204008914", stamp_date=date(2026, 12, 10),
                      has_handwritten_signature=True, seal_confidence=0.96)


def raw(page=1, total=1, lines=LINES, seal=SEAL, conf=0.97, doc=DocumentType.PHIEU_NHAP_KHO, dn="0000004204008914"):
    return PhieuExtractionRaw(
        document_type=doc, is_blurry_or_cropped=False, overall_confidence=conf, so_phieu="5209841720",
        ngay_thuc_hien=date(2026, 12, 10), so_don_hang="4204008914", delivery_note=dn, store_code="8412",
        supplier_name="2004819 CTY TNHH HẢI SẢN ĐẠI DƯƠNG XANH", page_number=page, total_pages=total,
        line_items=[LineItemRaw(stt=int(s), ma_hang=c, ten_hang=t, raw_quantity=q, uom=u) for s, c, t, q, u in lines],
        seal=seal)


_n = [0]


def page(r, caption="8412-10/12"):
    _n[0] += 1
    res = r1v.validate_and_triage(r, f"img{_n[0]}.jpg", "gemini", "gemini-3.5-flash-lite", caption)
    return Page(_n[0], 100 + _n[0], res.model_dump(mode="json"))


def test_parse_qty_thousands():
    assert [parse_qty(x) for x in ["8,450", "12,000", "1.250", "1.250.000", "1,250.5", "6", "abc"]] == [
        Decimal("8450"), Decimal("12000"), Decimal("1250"), Decimal("1250000"), Decimal("1250.5"), Decimal("6"), None
    ]


def test_current_r1_parser_is_caught():
    # Giả lập R1 cũ đọc '8,450' = 8.450 -> adapter phát hiện lệch QTY_PARSE_DISAGREE
    orig = r1v.parse_vn_quantity
    try:
        r1v.parse_vn_quantity = lambda s: Decimal(s.replace(",", "."))
        a = assemble([page(raw())])
    finally:
        r1v.parse_vn_quantity = orig
    assert sum(r.startswith("QTY_PARSE_DISAGREE") for r in a.review_reasons) == 3
    assert [l["qty_received"] for l in a.lines] == ["8450", "12000", "6200"]


def test_single_page_after_fix_is_clean():
    a = assemble([page(raw())])
    assert a.review_reasons == [], a.review_reasons
    assert a.po_numbers == ["4204008914"] and a.has_seal and a.seal_has_signature


def test_two_pages_seal_only_on_last_page_is_ok():
    p1 = page(raw(1, 2, LINES[:2], seal=None))
    p2 = page(raw(2, 2, LINES[2:]))
    assert p1.result["seal_status"] == "PENDING_ALL_PAGES"
    assert p1.result["status"] == "needs_review"
    a = assemble([p1, p2])
    assert a.review_reasons == [] and len(a.lines) == 3 and a.zalo_message_id == p2.zalo_message_id


def test_missing_page_waits():
    assert assemble([page(raw(1, 2, LINES[:2], seal=None))]) is None


def test_retake_keeps_best_photo():
    blurry = page(raw(conf=0.5))         # needs_review
    good = page(raw())                   # extracted
    a = assemble([blurry, good])
    assert a.chosen_page_ids == [good.page_id] and a.superseded_page_ids == [blurry.page_id]
    assert a.review_reasons == []


def test_no_seal_maps_to_r2_code():
    a = assemble([page(raw(seal=None))])
    assert a.review_reasons == ["FLAG_NO_SEAL"] and not a.has_seal


def test_delivery_note_not_treated_as_po():
    a = assemble([page(raw(dn="0000009999999999"))])
    assert a.po_numbers == ["4204008914"]


def test_caption_mismatch_is_kept_as_reason():
    a = assemble([page(raw(), caption="8413-10/12")])
    assert "STORE_MISMATCH" in a.review_reasons


def test_seal_date_and_supplier_checks():
    s = copy.deepcopy(SEAL)
    s.stamp_date = date(2026, 12, 11)
    r = raw(seal=s)
    r.supplier_name = "1234 CTY KHÁC"
    a = assemble([page(r)])
    assert any(x.startswith("SEAL_DATE_MISMATCH") for x in a.review_reasons)
    assert any(x.startswith("SUPPLIER_NOT_OBS") for x in a.review_reasons)


def test_non_document_ignored_other_document_reviewed():
    nd = raw(doc=DocumentType.NON_DOCUMENT)
    od = raw(doc=DocumentType.OTHER_DOCUMENT)
    assert page_status(page(nd).result) == "ignored"
    assert page_status(page(od).result) == "review"


if __name__ == "__main__":
    orig = r1v.parse_vn_quantity
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            r1v.parse_vn_quantity = orig
            try:
                fn(); print("ok  ", name)
            except AssertionError as e:
                fails += 1; print("FAIL", name, e)
    sys.exit(1 if fails else 0)
