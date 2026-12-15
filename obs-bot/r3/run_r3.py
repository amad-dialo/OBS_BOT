"""R3 runner · Kiểm tra bảng kê thanh toán.

Luồng: hộp thư (thư mục .eml) -> email mới của FreshMart+ -> file Excel đính kèm -> bang_ke + bang_ke_lines
       -> so với hoá đơn OBS (r3/compare.py) -> bang_ke.report -> email báo cáo cho kế toán OBS.

Bản học: hộp thư = thư mục mock/data/mailbox (đổi bằng biến BANG_KE_MAILBOX). Bản thật: thay read_mailbox()
bằng IMAP (Gmail/Office365), phần còn lại giữ nguyên.
Chạy lại bao nhiêu lần cũng được: mỗi email (Message-ID) chỉ xử lý 1 lần (bang_ke.source_ref UNIQUE),
email báo cáo có khoá chống gửi trùng (bang_ke_report:<Message-ID>).
Báo cáo là email NỘI BỘ cho kế toán OBS nên gửi luôn, không cần duyệt (giống email cảnh báo của R2).

Chạy:  python r3/run_r3.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "adapter"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bot import config, mailer  # noqa: E402
from bot.db import audit, connect  # noqa: E402
from compare import compare, summary_text  # noqa: E402
from r1_adapter import parse_qty  # noqa: E402  (cùng quy tắc số: dấu phẩy = hàng nghìn)

ACTOR = "bot:R3"
MAILBOX = Path(os.environ.get("BANG_KE_MAILBOX", ROOT / "mock" / "data" / "mailbox"))
SAVE_DIR = config.DATA_DIR / "bang_ke"
CLIENT_CODE = os.environ.get("BANG_KE_CLIENT", "FM")

HEADERS = {  # tên cột (bỏ dấu, chữ thường) -> trường
    "invoice_no": ("so hd", "so hoa don", "so hdon", "ma hd", "invoice", "invoice no", "so chung tu"),
    "invoice_date": ("ngay hd", "ngay hoa don", "ngay xuat", "invoice date", "ngay"),
    "amount": ("so tien", "thanh tien", "tong tien", "so tien thanh toan", "amount", "gia tri"),
}


def _plain(s) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).replace("đ", "d").replace("Đ", "D")
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower()).split())


def read_mailbox(folder: Path) -> list[tuple[Path, object]]:
    if not folder.exists():
        return []
    return [(f, BytesParser(policy=policy.default).parse(f.open("rb"))) for f in sorted(folder.glob("*.eml"))]


def excel_attachment(msg) -> tuple[str, bytes] | None:
    for part in msg.iter_attachments():
        name = part.get_filename() or ""
        if name.lower().endswith((".xlsx", ".xlsm")):
            return name, part.get_content()
    return None


def parse_bang_ke(path: Path) -> list[dict]:
    """Tìm dòng tiêu đề (có cột Số HĐ + Số tiền) rồi đọc các dòng bên dưới tới khi hết dữ liệu / gặp dòng Tổng."""
    from openpyxl import load_workbook

    ws = load_workbook(path, data_only=True).active
    rows = list(ws.iter_rows(values_only=True))
    cols, start = None, None
    for i, r in enumerate(rows):
        found = {}
        for j, cell in enumerate(r):
            p = _plain(cell)
            for field, names in HEADERS.items():
                if field not in found and p in names:
                    found[field] = j
        if "invoice_no" in found and "amount" in found:
            cols, start = found, i + 1
            break
    if cols is None:
        raise ValueError("Không tìm thấy dòng tiêu đề có cột 'Số HĐ' và 'Số tiền' trong file bảng kê")
    out = []
    for i, r in enumerate(rows[start:], start=start + 1):  # i = số dòng Excel (đếm từ 1)
        def cell(f):
            return r[cols[f]] if f in cols and cols[f] < len(r) else None
        no, amt, dt = cell("invoice_no"), cell("amount"), cell("invoice_date")
        if all(v in (None, "") for v in r):
            continue
        if _plain(no).startswith(("tong", "cong")) or _plain(r[0]).startswith(("tong", "cong")):
            break  # dòng Tổng cộng
        if isinstance(amt, (int, float)):
            amount = amt
        else:
            q = parse_qty(str(amt).replace("đ", "").replace("VND", "").strip()) if amt not in (None, "") else None
            amount = float(q) if q is not None else None
        if isinstance(dt, datetime):
            dt = dt.date()
        elif isinstance(dt, str) and re.fullmatch(r"\d{1,2}[/.]\d{1,2}[/.]\d{4}", dt.strip()):
            d, m, y = re.split(r"[/.]", dt.strip())
            dt = date(int(y), int(m), int(d))
        out.append({"row": i, "invoice_no": None if no in (None, "") else str(no).strip(),
                    "invoice_date": dt.isoformat() if isinstance(dt, date) else dt, "amount": amount})
    return out


def process_email(cur, path: Path, msg) -> dict | None:
    ref = (msg["Message-ID"] or f"file:{path.name}").strip()
    cur.execute("SELECT 1 FROM bang_ke WHERE source_ref=%s", (ref,))
    if cur.fetchone():
        return None  # đã xử lý
    try:
        received = parsedate_to_datetime(msg["Date"]) if msg["Date"] else datetime.now().astimezone()
    except Exception:  # noqa: BLE001
        received = datetime.now().astimezone()
    att = excel_attachment(msg)
    file_path, lines, report = None, [], None
    if att is None:
        report = {"ok": False, "error": "Email không có file Excel bảng kê đính kèm"}
    else:
        SAVE_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", ref.strip("<>"))[:80]
        fp = SAVE_DIR / f"{safe}__{Path(att[0]).name}"
        fp.write_bytes(att[1])
        file_path = str(fp)
        try:
            lines = parse_bang_ke(fp)
        except Exception as e:  # noqa: BLE001
            report = {"ok": False, "error": f"Không đọc được file bảng kê: {e}"}

    cur.execute("INSERT INTO bang_ke (source_ref, received_at, file_path) VALUES (%s,%s,%s) RETURNING id",
                (ref, received, file_path))
    bk_id = cur.fetchone()["id"]
    for ln in lines:
        cur.execute("INSERT INTO bang_ke_lines (bang_ke_id, invoice_no, amount, raw) VALUES (%s,%s,%s,%s)",
                    (bk_id, ln["invoice_no"], ln["amount"], json.dumps(ln, default=str)))

    if report is None:
        # HĐ OBS đang nợ của khách này, xuất trước/đúng ngày nhận bảng kê
        cur.execute("""SELECT i.invoice_no, i.po_no, i.store_code, i.issue_date, i.amount, i.status
                       FROM invoices i JOIN clients c ON c.id=i.client_id
                       WHERE c.code=%s AND i.invoice_no IS NOT NULL AND i.status IN ('issued','partial')
                         AND (i.issue_date IS NULL OR i.issue_date <= %s)""", (CLIENT_CODE, received.date()))
        open_inv = cur.fetchall()
        cur.execute("""SELECT i.invoice_no, i.status FROM invoices i JOIN clients c ON c.id=i.client_id
                       WHERE c.code=%s AND i.status IN ('paid','cancelled')""", (CLIENT_CODE,))
        report = compare(lines, open_inv, other_invoices=cur.fetchall())
    report.update({"from": str(msg["From"] or ""), "subject": str(msg["Subject"] or ""), "file": file_path})
    cur.execute("UPDATE bang_ke SET report=%s WHERE id=%s", (json.dumps(report, default=str), bk_id))

    body = (f"Bảng kê nhận lúc {received:%H:%M %d/%m/%Y} từ {msg['From']}\nTiêu đề: {msg['Subject']}\n\n"
            + (summary_text(report) if "error" not in report else "LỖI: " + report["error"])
            + "\n\nXem chi tiết: dashboard → tab Bảng kê.")
    status = "KHỚP" if report.get("ok") else "CÓ CHÊNH LỆCH" if "error" not in report else "LỖI"
    mailer.send(cur, key=f"bang_ke_report:{ref}", kind="alert", to=mailer.ACCOUNTANT,
                subject=f"[OBS bot] Kiểm tra bảng kê FreshMart+: {status}", body=body,
                attachment=file_path, actor=ACTOR)
    audit(cur, ACTOR, "bang_ke_checked", "bang_ke", bk_id,
          {"ok": report.get("ok"), "counts": report.get("counts"), "error": report.get("error")})
    return {"id": bk_id, "ref": ref, "status": status, "counts": report.get("counts"), "error": report.get("error")}


def run() -> list[dict]:
    done = []
    with connect() as conn, conn.cursor() as cur:
        for path, msg in read_mailbox(MAILBOX):
            try:
                with conn.transaction():  # mỗi email 1 giao dịch: 1 email lỗi không làm hỏng các email khác
                    r = process_email(cur, path, msg)
            except Exception as e:  # noqa: BLE001
                print(f"  ! {path.name}: lỗi {e} -> bỏ qua, lượt sau thử lại")
                continue
            if r:
                done.append(r)
                print(f"  bảng kê #{r['id']} {path.name}: {r['status']} {r['counts'] or r['error']}")
    print(f"R3: {len(done)} bảng kê mới (hộp thư {MAILBOX})")
    return done


if __name__ == "__main__":
    run()
