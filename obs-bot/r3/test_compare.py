import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import compare, summary_text  # noqa: E402

INV = [
    {"invoice_no": "HD261200001", "po_no": "P1", "store_code": "8412", "issue_date": "2026-12-11", "amount": 842200000},
    {"invoice_no": "HD261200002", "po_no": "P2", "store_code": "8412", "issue_date": "2026-12-11", "amount": 19000000},
    {"invoice_no": "HD261200003", "po_no": "P3", "store_code": "8415", "issue_date": "2026-12-11", "amount": 5000000},
]


def L(row, no, amt, d=None):
    return {"row": row, "invoice_no": no, "amount": amt, "invoice_date": d}


def test_all_match():
    r = compare([L(6, "HD261200001", 842200000), L(7, " hd261200002 ", 19000000.0), L(8, "HD261200003", 5000000)], INV)
    assert r["ok"] and r["counts"]["matched"] == 3 and r["total_bang_ke"] == "866200000"


def test_every_problem_type():
    lines = [L(6, "HD261200001", 842200000), L(7, "HD261200001", 842200000),   # trùng
             L(8, "HD261200002", 18950000),                                      # lệch -50k
             L(9, "HD999", 1),                                                    # thừa
             L(10, None, 5), L(11, "HD261200004", None)]                          # không đọc được
    r = compare(lines, INV, other_invoices=[{"invoice_no": "HD000", "status": "paid"}])
    assert not r["ok"]
    assert [d["invoice_no"] for d in r["duplicates"]] == ["HD261200001"]
    assert r["amount_diff"][0]["diff"] == "-50000"
    assert [e["invoice_no"] for e in r["extra"]] == ["HD999"]
    assert [m["invoice_no"] for m in r["missing"]] == ["HD261200003"]   # P3 không có trong bảng kê
    assert r["counts"]["unreadable"] == 2
    assert "LỆCH TIỀN" in summary_text(r) and "THIẾU" in summary_text(r)


def test_paid_invoice_listed_is_extra_with_reason():
    r = compare([L(6, "HD000", 10)], [], other_invoices=[{"invoice_no": "HD000", "status": "paid"}])
    assert r["extra"][0]["reason"] == "HĐ OBS đã paid"


def test_tolerance():
    r = compare([L(6, "HD261200003", 4999999)], INV[2:], tolerance=Decimal("1"))
    assert r["ok"]


def test_date_diff_is_note_only():
    r = compare([L(6, "HD261200003", 5000000, "2026-12-10")], INV[2:])
    assert r["ok"] and r["date_diff"][0]["bang_ke"] == "2026-12-10"
