"""Giả lập kế toán FreshMart+ gửi email "Danh sách bảng kê thanh toán" (file Excel đính kèm) cho OBS.

Lấy các hoá đơn đã xuất trong AMIS giả (mock/data/mock.db) rồi viết ra:
  mock/data/mailbox/<thời gian>.eml   1 email = 1 bảng kê, có file .xlsx đính kèm
Mặc định CỐ Ý cài lỗi để thử R3:
  - 1 hoá đơn bị gõ thiếu 50,000đ             -> LỆCH TIỀN
  - hoá đơn xuất sau cùng không có trong bảng  -> THIẾU
  - 1 số hoá đơn lạ OBS không có               -> THỪA
  - 1 hoá đơn bị lặp 2 dòng                    -> TRÙNG
  - 1 dòng số tiền gõ dạng chữ "19,000,000"    -> vẫn phải đọc đúng (dấu phẩy = hàng nghìn)
Chạy:  python mock/make_bang_ke.py           (có lỗi)
       python mock/make_bang_ke.py --clean   (bảng kê đúng hết)
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font

DATA = Path(__file__).resolve().parent / "data"
MAILBOX = DATA / "mailbox"


def load_invoices() -> list[dict]:
    db = sqlite3.connect(DATA / "mock.db")
    db.row_factory = sqlite3.Row
    rows = db.execute("""SELECT i.invoice_no, i.total, i.issued_at, o.po_no, o.store_code
                         FROM amis_invoices i JOIN amis_orders o ON o.order_no=i.order_no
                         ORDER BY i.issued_at, i.invoice_no""").fetchall()
    return [dict(r) for r in rows]


def build_lines(invs: list[dict], clean: bool) -> tuple[list[dict], list[str]]:
    lines = [{"no": i["invoice_no"], "date": i["issued_at"][:10], "po": i["po_no"], "store": i["store_code"],
              "amount": float(i["total"])} for i in invs]
    notes = []
    if clean or len(lines) < 3:
        if not clean:
            notes.append("ít hơn 3 hoá đơn -> không cài lỗi")
        return lines, notes
    dropped = lines.pop()                                          # THIẾU
    notes.append(f"thiếu {dropped['no']}")
    lines[1] = {**lines[1], "amount": lines[1]["amount"] - 50_000}  # LỆCH
    notes.append(f"lệch -50,000đ ở {lines[1]['no']}")
    if len(lines) > 2:
        lines[2] = {**lines[2], "amount": f"{lines[2]['amount']:,.0f}"}  # số tiền dạng chữ
        notes.append(f"số tiền dạng chữ ở {lines[2]['no']}")
    lines.append({**lines[0]})                                     # TRÙNG
    notes.append(f"trùng {lines[0]['no']}")
    lines.append({"no": "HD26129999", "date": lines[0]["date"], "po": "4204999999", "store": "8412",
                  "amount": 12_345_000.0})                         # THỪA
    notes.append("thừa HD26129999")
    return lines, notes


def write_xlsx(lines: list[dict], path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Bang ke"
    ws.append(["DANH SÁCH BẢNG KÊ THANH TOÁN"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["Khách hàng: FreshMart+", None, "Nhà cung cấp: 2004819 CTY TNHH HẢI SẢN ĐẠI DƯƠNG XANH"])
    ws.append([f"Ngày lập: {datetime.now():%d/%m/%Y}"])
    ws.append([])
    ws.append(["STT", "Số HĐ", "Ngày HĐ", "Số PO", "Cửa hàng", "Số tiền"])
    for c in ws[5]:
        c.font = Font(bold=True)
    total = 0.0
    for n, ln in enumerate(lines, start=1):
        d = datetime.strptime(ln["date"], "%Y-%m-%d").strftime("%d/%m/%Y")
        ws.append([n, ln["no"], d, ln["po"], ln["store"], ln["amount"]])
        total += float(str(ln["amount"]).replace(",", ""))
    ws.append([None, "Tổng cộng", None, None, None, total])
    for col, w in zip("ABCDEF", (6, 14, 12, 13, 10, 16)):
        ws.column_dimensions[col].width = w
    wb.save(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", action="store_true", help="bảng kê đúng hết, không cài lỗi")
    a = ap.parse_args()
    invs = load_invoices()
    if not invs:
        print("AMIS giả chưa có hoá đơn nào. Duyệt + chạy Executor trước để xuất hoá đơn.")
        return 1
    lines, notes = build_lines(invs, a.clean)
    MAILBOX.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    stem = f"bangke_{now:%Y%m%d_%H%M%S}"
    xlsx = MAILBOX / f"{stem}.xlsx"
    write_xlsx(lines, xlsx)

    msg = EmailMessage()
    msg["From"] = "ketoan.ap@freshmart.example"
    msg["To"] = "ketoan@obs.example"
    msg["Subject"] = f"Danh sách bảng kê thanh toán OBS - {now:%d/%m/%Y}"
    msg["Date"] = format_datetime(now)
    msg["Message-ID"] = make_msgid(idstring=stem, domain="freshmart.example")
    msg.set_content("Kính gửi OBS,\nFreshMart+ gửi danh sách bảng kê thanh toán kỳ này (file đính kèm).\nTrân trọng.")
    msg.add_attachment(xlsx.read_bytes(), maintype="application",
                       subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=f"BangKe_OBS_{now:%d%m%Y}.xlsx")
    tmp = MAILBOX / f".{stem}.eml.tmp"
    tmp.write_bytes(bytes(msg))
    tmp.replace(MAILBOX / f"{stem}.eml")   # ghi xong mới đổi tên -> R3 không đọc file viết dở
    xlsx.unlink()
    print(f"OK: {MAILBOX / (stem + '.eml')} · {len(lines)} dòng" + (f" · cài lỗi: {', '.join(notes)}" if notes else " · không lỗi"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
