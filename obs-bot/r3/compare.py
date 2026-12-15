"""R3 · So bảng kê thanh toán của FreshMart+ với hoá đơn OBS đã xuất. Logic thuần, không đụng DB -> dễ test.

Đầu vào:
  lines     : các dòng đọc từ file bảng kê  [{row, invoice_no, invoice_date, amount}]
  invoices  : hoá đơn OBS đã xuất, CHƯA thanh toán xong, xuất trước ngày nhận bảng kê
              [{invoice_no, po_no, store_code, issue_date, amount, status}]
Kết quả (dict, ghi vào bang_ke.report):
  matched      khớp số HĐ + số tiền
  amount_diff  có số HĐ nhưng số tiền lệch quá tolerance
  extra        bảng kê có, OBS không có (hoặc HĐ đã thanh toán xong / đã huỷ)
  missing      OBS đã xuất, chưa thanh toán, không có trong bảng kê
  duplicates   1 số HĐ xuất hiện nhiều dòng trong bảng kê
  unreadable   dòng thiếu số HĐ hoặc số tiền đọc không được
  date_diff    ngày HĐ trên bảng kê khác ngày xuất (chỉ để tham khảo, không làm ok=False)
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal


def norm_invoice_no(s) -> str | None:
    if s is None:
        return None
    t = re.sub(r"\s+", "", str(s)).upper()
    return t or None


def compare(lines: list[dict], invoices: list[dict], tolerance: Decimal = Decimal("0"),
            other_invoices: list[dict] | None = None) -> dict:
    """other_invoices: HĐ OBS không còn nợ (paid/cancelled) -> nếu bảng kê có thì báo 'extra' kèm lý do."""
    obs = {norm_invoice_no(i["invoice_no"]): i for i in invoices if i.get("invoice_no")}
    others = {norm_invoice_no(i["invoice_no"]): i for i in (other_invoices or []) if i.get("invoice_no")}

    rows_by_no: dict[str, list[dict]] = defaultdict(list)
    unreadable = []
    for ln in lines:
        no = norm_invoice_no(ln.get("invoice_no"))
        if not no or ln.get("amount") is None:
            unreadable.append({"row": ln.get("row"), "invoice_no": ln.get("invoice_no"), "amount": _s(ln.get("amount")),
                               "reason": "thiếu số HĐ" if not no else "không đọc được số tiền"})
            continue
        rows_by_no[no].append(ln)

    matched, amount_diff, extra, duplicates, date_diff = [], [], [], [], []
    for no, rows in rows_by_no.items():
        if len(rows) > 1:
            duplicates.append({"invoice_no": no, "rows": [r.get("row") for r in rows],
                               "amounts": [_s(r["amount"]) for r in rows]})
        ln = rows[0]  # so dòng đầu; các dòng trùng đã báo riêng
        inv = obs.get(no)
        if inv is None:
            why = f"HĐ OBS đã {others[no]['status']}" if no in others else "OBS không có HĐ này"
            extra.append({"invoice_no": no, "row": ln.get("row"), "amount": _s(ln["amount"]), "reason": why})
            continue
        bk, ob = Decimal(str(ln["amount"])), Decimal(str(inv["amount"]))
        item = {"invoice_no": no, "po_no": inv.get("po_no"), "store_code": inv.get("store_code"), "row": ln.get("row")}
        if abs(bk - ob) > tolerance:
            amount_diff.append({**item, "bang_ke": _s(bk), "obs": _s(ob), "diff": _s(bk - ob)})
        else:
            matched.append({**item, "amount": _s(ob)})
        if ln.get("invoice_date") and inv.get("issue_date") and str(ln["invoice_date"]) != str(inv["issue_date"]):
            date_diff.append({"invoice_no": no, "bang_ke": str(ln["invoice_date"]), "obs": str(inv["issue_date"])})

    missing = [{"invoice_no": no, "po_no": i.get("po_no"), "store_code": i.get("store_code"),
                "issue_date": str(i.get("issue_date")), "amount": _s(i["amount"])}
               for no, i in sorted(obs.items()) if no not in rows_by_no]

    total_bk = sum((Decimal(str(r["amount"])) for rows in rows_by_no.values() for r in rows), Decimal("0"))
    ok = not (amount_diff or extra or missing or duplicates or unreadable)
    return {
        "ok": ok,
        "counts": {"lines": len(lines), "matched": len(matched), "amount_diff": len(amount_diff), "extra": len(extra),
                   "missing": len(missing), "duplicates": len(duplicates), "unreadable": len(unreadable)},
        "total_bang_ke": _s(total_bk),
        "total_matched": _s(sum((Decimal(m["amount"]) for m in matched), Decimal("0"))),
        "matched": matched, "amount_diff": amount_diff, "extra": extra, "missing": missing,
        "duplicates": duplicates, "unreadable": unreadable, "date_diff": date_diff,
    }


def _s(x) -> str | None:
    if x is None:
        return None
    d = Decimal(str(x))
    return str(d.quantize(Decimal("1")) if d == d.to_integral() else d)


def summary_text(report: dict) -> str:
    """Nội dung email báo cáo cho kế toán OBS."""
    c = report["counts"]
    out = [f"Kết quả: {'KHỚP HẾT' if report['ok'] else 'CÓ CHÊNH LỆCH — cần xem'}",
           f"Số dòng bảng kê: {c['lines']} · khớp {c['matched']} · lệch tiền {c['amount_diff']} · thừa {c['extra']} · "
           f"thiếu {c['missing']} · trùng {c['duplicates']} · không đọc được {c['unreadable']}",
           f"Tổng tiền bảng kê: {int(Decimal(report['total_bang_ke'])):,}đ · tổng khớp: {int(Decimal(report['total_matched'])):,}đ", ""]

    def money(v):
        return f"{int(Decimal(v)):,}đ" if v is not None else "?"
    if report["amount_diff"]:
        out.append("LỆCH TIỀN (bảng kê vs hoá đơn OBS):")
        out += [f"  - {d['invoice_no']} (PO {d['po_no']}): bảng kê {money(d['bang_ke'])}, OBS {money(d['obs'])}, "
                f"chênh {money(d['diff'])}" for d in report["amount_diff"]]
    if report["missing"]:
        out.append("THIẾU (OBS đã xuất, chưa được thanh toán, không có trong bảng kê):")
        out += [f"  - {m['invoice_no']} (PO {m['po_no']}, cửa hàng {m['store_code']}): {money(m['amount'])}"
                for m in report["missing"]]
    if report["extra"]:
        out.append("THỪA (bảng kê có nhưng không khớp hoá đơn OBS đang nợ):")
        out += [f"  - dòng {e['row']}: {e['invoice_no']} {money(e['amount'])} — {e['reason']}" for e in report["extra"]]
    if report["duplicates"]:
        out.append("TRÙNG (1 hoá đơn xuất hiện nhiều dòng):")
        out += [f"  - {d['invoice_no']}: dòng {d['rows']}" for d in report["duplicates"]]
    if report["unreadable"]:
        out.append("KHÔNG ĐỌC ĐƯỢC:")
        out += [f"  - dòng {u['row']}: {u['reason']}" for u in report["unreadable"]]
    if report["date_diff"]:
        out.append("Ghi chú — ngày HĐ khác (không tính là lỗi):")
        out += [f"  - {d['invoice_no']}: bảng kê {d['bang_ke']}, OBS {d['obs']}" for d in report["date_diff"]]
    return "\n".join(out)
