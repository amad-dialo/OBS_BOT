"""Sinh DỮ LIỆU GIẢ cho 2 hệ thống bên ngoài (AMIS, portal FreshMart+) + hộp thư ảnh phiếu + danh mục.

Không giả lập Zalo nữa: ảnh phiếu tài xế gửi được thả vào 1 THƯ MỤC (inbox), mỗi "tin" là 1 file .json
(người gửi, giờ gửi, caption, danh sách ảnh) nằm cạnh ảnh. Bot R1 đọc thư mục này.

Mỗi PO là 1 "tình huống" kế toán hay gặp. Chạy:  python mock/generate.py
Kết quả:
  mock/data/mock.db          SQLite = "database" của AMIS / portal giả (KHÔNG phải Postgres của bot)
  mock/data/inbox/*.png      ảnh phiếu nhập kho vẽ bằng Pillow (giống bố cục phiếu thật)
  mock/data/inbox/*.json     1 file = 1 tin gửi ảnh: {id, sender_id, sender_name, ts, text, images}
  mock/data/truth/*.json     "đáp án" của từng ảnh -> extractor giả dùng khi không có API key
  masterdata/*.csv           danh mục: hàng hoá, cửa hàng (file Excel trên Drive), khách hàng
"""
from __future__ import annotations

import csv
import json
import random
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
MASTER = ROOT.parent / "masterdata"
FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts", "/Library/Fonts", "/System/Library/Fonts/Supplemental"]

# ---------------- Danh mục ----------------
ITEMS = {  # mã FreshMart+ : (mã AMIS, tên, ĐVT, đơn giá)
    "10824109": ("OBS-SALMON", "Cá Hồi Nauy Fillet Tươi 2-3kg/miếng", "KILOGRAM", 520_000),
    "10824115": ("OBS-THU", "Cá Thu Phấn Cắt Khúc Khay 500g", "KHAY", 45_000),
    "10824204": ("OBS-TOM", "Tôm Sú Tươi Size 25-30 con/kg", "KILOGRAM", 310_000),
    "10824310": ("OBS-MUC", "Mực Ống Tươi Size 10-12 con/kg", "KILOGRAM", 260_000),
    "10824415": ("OBS-NGAO", "Ngao Trắng Sạch Khay 1kg", "KHAY", 38_000),
}
STORES = {  # mã : (tên trên phiếu, tên trên dấu, email người phụ trách - file Excel Drive)
    "8412": ("8412 FM+ HBT 142 Nguyễn Du", "FM+ HBT 142 NGUYỄN DU", "phutrach.8412@freshmart.example"),
    "8415": ("8415 FM+ CG 88 Trần Duy Hưng", "FM+ CG 88 TRẦN DUY HƯNG", "phutrach.8415@freshmart.example"),
    "8420": ("8420 FM+ TX 25 Nguyễn Trãi", "FM+ TX 25 NGUYỄN TRÃI", "phutrach.8420@freshmart.example"),
}
CLIENT = ("FM", "FreshMart+", "ketoan.ap@freshmart.example", 30, "end_of_month")
SUPPLIER = "2004819 CTY TNHH HẢI SẢN ĐẠI DƯƠNG XANH"
PO_DATE, DELIVERY = "2026-12-09", "2026-12-10"
T0 = datetime(2026, 12, 10, 8, 0)

# ---------------- Tình huống ----------------
# lines: mã -> (SL trên PO, SL trên đơn AMIS, SL thực nhận trên phiếu)
SCENARIOS = [
    dict(id="S1", po="4204009001", store="8412", note="Khớp hoàn toàn -> MATCH",
         lines={"10824109": (1250, 1250, 1250), "10824204": (620, 620, 620)},
         sends=[dict(t=0, sender="u1", caption="8412-10/12")]),
    dict(id="S2", po="4204009002", store="8415", note="Giao thiếu mực 40kg -> HOLD SHORT_DELIVERY",
         lines={"10824310": (2000, 2000, 1960), "10824415": (300, 300, 300)},
         sends=[dict(t=5, sender="u2", caption="8415-10/12")]),
    dict(id="S3", po="4204009003", store="8420", note="Đơn giá tôm trên AMIS khác PO -> HOLD PRICE_MISMATCH",
         lines={"10824115": (1200, 1200, 1200), "10824204": (400, 400, 400)}, amis_price={"10824204": 300_000},
         sends=[dict(t=9, sender="u1", caption="8420-10/12")]),
    dict(id="S4", po="4204009004", store="8412", note="Phiếu KHÔNG có dấu -> vẫn xuất HĐ, không gửi phiếu, báo kế toán",
         lines={"10824415": (500, 500, 500)}, seal=None,
         sends=[dict(t=14, sender="u2", caption="8412-10/12")]),
    dict(id="S5", po="4204009005", store="8415", note="Phiếu 2 trang gửi dạng album 1 caption, dấu ở trang 2 -> MATCH",
         lines={"10824109": (900, 900, 900), "10824115": (2400, 2400, 2400), "10824204": (750, 750, 750),
                "10824310": (1100, 1100, 1100), "10824415": (640, 640, 640)},
         pages=[["10824109", "10824115", "10824204"], ["10824310", "10824415"]],
         sends=[dict(t=20, sender="u1", caption="8415-10/12", album=True)]),
    dict(id="S6", po="4204009006", store="8420", note="Ảnh đầu bị mờ, 3 phút sau chụp lại -> lấy ảnh chụp lại -> MATCH",
         lines={"10824109": (800, 800, 800)},
         sends=[dict(t=26, sender="u2", caption="8420-10/12", blurry=True), dict(t=29, sender="u2", caption="8420-10/12")]),
    dict(id="S8", po="4204009007", store="8412", note="Ảnh không caption, caption gửi riêng 40 giây sau -> MATCH",
         lines={"10824204": (1500, 1500, 1500)},
         sends=[dict(t=33, sender="u1", caption=None, caption_after_s=40)]),
    dict(id="S9", po="4204009008", store="8415", note="AMIS gõ nhầm 9,000 thay vì 900 -> HOLD; Minh bấm 'Sửa AMIS theo phiếu' -> MATCH",
         lines={"10824109": (900, 9000, 900)},
         sends=[dict(t=38, sender="u2", caption="8415-10/12")]),
]
EXTRA_IMAGES = [  # ảnh không phải phiếu
    dict(id="S7", t=12, sender="u1", kind="truck", text="xe tới kho 8412 rồi nhé", note="Ảnh xe giao hàng -> IGNORED"),
    dict(id="S10", t=41, sender="u2", kind="return_slip", text=None, note="Phiếu TRẢ hàng (tài liệu khác) -> người xem"),
]
SENDERS = {"u1": "Tài xế Hùng", "u2": "Tài xế Nam"}


# ---------------- Vẽ ảnh ----------------

def _font(size: int, bold=False, serif=True):
    name = ("DejaVuSerif" if serif else "DejaVuSans") + ("-Bold" if bold else "") + ".ttf"
    for d in FONT_DIRS:
        for n in (name, "arial.ttf" if not bold else "arialbd.ttf"):
            if (Path(d) / n).exists():
                return ImageFont.truetype(str(Path(d) / n), size)
    return ImageFont.load_default()


def fmt_qty(q: float) -> str:
    """In kiểu phiếu FreshMart+: dấu phẩy ngăn cách hàng nghìn (Minh chốt)."""
    return f"{q:,.0f}"


def render_phieu(so_phieu, po, store, codes, qty, page, total, seal, blurry=False) -> Image.Image:
    W, H = 1188, 1160
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.text((86, 85), "Fresh", font=_font(40, True, False), fill="#1f2a44")
    d.text((205, 85), "Mart+", font=_font(40, True, False), fill="#d33")
    d.text((86, 135), "TƯƠI NGON THƯỢNG HẠNG", font=_font(15, serif=False), fill="#444")
    d.text((1010, 90), f"Trang {page} / {total}", font=_font(17), fill="black")
    d.text((935, 118), "10.12.2026 08:42:15", font=_font(17), fill="black")
    d.text((850, 150), "PHIẾU NHẬP KHO", font=_font(26, True), fill="black")
    d.text((86, 185), "Biên nhận hàng cho đơn hàng vào nhà kho/lưu kho", font=_font(19, True), fill="black")
    d.rectangle((86, 220, 1095, 258), fill="#d5d9e0")
    d.text((98, 228), "Thông tin", font=_font(19, True), fill="black")
    d.text((893, 228), f"Số Phiếu {so_phieu}", font=_font(19, True), fill="black")
    rows = [("Ngày thực hiện", "10.12.2026"), ("Số đơn hàng", po), ("Cửa hàng / kho", STORES[store][0]),
            ("Nhóm mua hàng", "101 T.P tươi sống CB"), ("Nhà cung cấp", SUPPLIER), ("Delivery Note", "000000" + po)]
    for i, (k, v) in enumerate(rows):
        d.text((95, 275 + i * 35), k, font=_font(18, True), fill="black")
        d.text((260, 275 + i * 35), v, font=_font(18), fill="black")
    d.text((765, 275), "Email", font=_font(18, True), fill="black")
    d.text((877, 275), f"kho.{store}@freshmart.example", font=_font(16), fill="black")
    d.rectangle((86, 500, 1095, 540), fill="#d5d9e0")
    for x, h in [(95, "STT"), (163, "Mã hàng"), (305, "Tên hàng"), (858, "Số lượng"), (962, "ĐVT")]:
        d.text((x, 510), h, font=_font(18, True), fill="black")
    for i, c in enumerate(codes):
        y = 550 + i * 40
        d.text((95, y), str((i + 1) * 10), font=_font(18), fill="black")
        d.text((163, y), c, font=_font(18), fill="black")
        d.text((305, y), ITEMS[c][1], font=_font(18), fill="black")
        q = fmt_qty(qty[c])
        d.text((935 - d.textlength(q, font=_font(18)), y), q, font=_font(18), fill="black")
        d.text((962, y), ITEMS[c][2], font=_font(18), fill="black")
        d.line((86, y + 32, 1095, y + 32), fill="#bbb")
    if seal:
        red, blue = "#c0392b", "#1f3a93"
        sx, sy = 680, 760
        d.rectangle((sx, sy, sx + 362, sy + 200), outline=red, width=3)
        d.text((sx + 40, sy + 15), STORES[store][1], font=_font(17, True), fill=red)
        d.line((sx + 22, sy + 45, sx + 335, sy + 42), fill=red, width=2)
        d.text((sx + 80, sy + 52), "ĐÃ NHẬN HÀNG", font=_font(22, True), fill=red)
        d.text((sx + 25, sy + 92), "SỐ PO/TO:", font=_font(17), fill=red)
        d.text((sx + 125, sy + 88), po, font=_font(19, True), fill=blue)
        d.text((sx + 25, sy + 122), "Ngày   10  tháng  12  năm  2026", font=_font(17), fill=red)
        d.text((sx + 108, sy + 150), "Chữ ký người nhận", font=_font(16), fill=red)
        if seal.get("signature", True):
            pts = [(sx + 140 + k * 6, sy + 185 + int(8 * __import__("math").sin(k / 2))) for k in range(16)]
            d.line(pts, fill=blue, width=2)
    if blurry:
        img = img.rotate(4, fillcolor="white").filter(ImageFilter.GaussianBlur(6))
    return img


def render_truck() -> Image.Image:
    img = Image.new("RGB", (900, 600), "#9ec5e8")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 420, 900, 600), fill="#777")
    d.rectangle((120, 220, 560, 420), fill="#eee", outline="black", width=3)
    d.rectangle((560, 290, 720, 420), fill="#3b6", outline="black", width=3)
    for x in (200, 470, 650):
        d.ellipse((x - 40, 390, x + 40, 470), fill="black")
    d.text((150, 300), "HẢI SẢN ĐẠI DƯƠNG XANH", font=_font(26, True, False), fill="#1f3a93")
    return img


def render_return_slip() -> Image.Image:
    img = Image.new("RGB", (1000, 700), "white")
    d = ImageDraw.Draw(img)
    d.text((330, 60), "PHIẾU TRẢ HÀNG", font=_font(32, True), fill="black")
    d.text((80, 160), "Cửa hàng: 8415 FM+ CG 88 Trần Duy Hưng", font=_font(20), fill="black")
    d.text((80, 200), "Lý do: hàng không đạt chất lượng", font=_font(20), fill="black")
    d.text((80, 260), "10824310  Mực Ống Tươi Size 10-12 con/kg      15  KILOGRAM", font=_font(18), fill="black")
    return img


def truth_for(so_phieu, po, store, codes, qty, page, total, seal, blurry) -> dict:
    """Đáp án = đúng schema PhieuExtractionRaw của repo R1 (OBS_BOT)."""
    if blurry:
        return {"document_type": "UNREADABLE", "is_blurry_or_cropped": True, "overall_confidence": 0.3,
                "line_items": [], "seal": None, "notes": "Ảnh mờ, nghiêng"}
    return {
        "document_type": "PHIEU_NHAP_KHO", "is_blurry_or_cropped": False, "overall_confidence": 0.96,
        "so_phieu": so_phieu, "ngay_thuc_hien": DELIVERY, "so_don_hang": po, "delivery_note": "000000" + po,
        "store_code": store, "store_name": STORES[store][0], "store_email": f"kho.{store}@freshmart.example",
        "nhom_mua_hang": "101 T.P tươi sống CB", "supplier_name": SUPPLIER,
        "page_number": page, "total_pages": total,
        "line_items": [{"stt": (i + 1) * 10, "ma_hang": c, "ten_hang": ITEMS[c][1], "raw_quantity": fmt_qty(qty[c]),
                        "uom": ITEMS[c][2]} for i, c in enumerate(codes)],
        "seal": None if not seal or page != total else {
            "has_seal": True, "stamp_text_matched": True, "stamp_store": STORES[store][1], "stamp_po_number": po,
            "stamp_date": DELIVERY, "has_handwritten_signature": seal.get("signature", True),
            "seal_confidence": 0.95, "seal_notes": None},
        "notes": None,
    }


# ---------------- Ghi ra ----------------

INBOX = DATA / "inbox"


def write_truth_index() -> None:
    """truth/index.json: hash ảnh -> tên ảnh (để extractor giả vẫn tìm ra đáp án nếu ảnh bị đổi tên)."""
    import hashlib
    idx = {hashlib.sha256(f.read_bytes()).hexdigest(): f.name for f in INBOX.glob("*.png")}
    (DATA / "truth" / "index.json").write_text(json.dumps(idx, indent=1), encoding="utf-8")


def write_inbox_msg(mid: str, sender: str, ts: datetime, text, images: list[str]) -> None:
    """Ghi 1 "tin gửi ảnh" vào inbox. Ghi file tạm rồi đổi tên để bot không đọc phải file viết dở."""
    tmp = INBOX / f".{mid}.json.tmp"
    tmp.write_text(json.dumps({"id": mid, "sender_id": sender, "sender_name": SENDERS.get(sender, sender),
                               "ts": ts.isoformat(), "text": text, "images": images}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(INBOX / f"{mid}.json")


def next_msg_id(prefix: str) -> str:
    return f"{prefix}{len(list(INBOX.glob(f'{prefix}*.json'))) + 1:03d}"


def main() -> None:
    random.seed(7)
    if DATA.exists():
        shutil.rmtree(DATA)
    INBOX.mkdir(parents=True)
    (DATA / "truth").mkdir()
    MASTER.mkdir(exist_ok=True)

    db = sqlite3.connect(DATA / "mock.db")
    db.executescript("""
    CREATE TABLE amis_orders (order_no TEXT PRIMARY KEY, customer TEXT, customer_email TEXT, store_code TEXT,
                              po_no TEXT, order_date TEXT, status TEXT DEFAULT 'Chưa xuất HĐ');
    CREATE TABLE amis_lines (order_no TEXT, sku TEXT, name TEXT, qty REAL, price REAL);
    CREATE TABLE amis_invoices (invoice_no TEXT PRIMARY KEY, order_no TEXT, total REAL, issued_at TEXT);
    CREATE TABLE portal_pos (po_no TEXT PRIMARY KEY, store_code TEXT, po_date TEXT, status TEXT);
    CREATE TABLE portal_lines (po_no TEXT, fm_code TEXT, name TEXT, qty REAL, price REAL);
    """)
    msgs: list[tuple] = []
    n_msg = [0]

    def add_msg(t: datetime, sender: str, text, images):
        n_msg[0] += 1
        mid = f"m{n_msg[0]:03d}"
        msgs.append((mid, sender, t, text, images))
        return mid

    for i, s in enumerate(SCENARIOS, start=1):
        po, store = s["po"], s["store"]
        order_no = f"DH{i:05d}"
        db.execute("INSERT INTO portal_pos VALUES (?,?,?,?)", (po, store, PO_DATE, "Đã duyệt"))
        db.execute("INSERT INTO amis_orders (order_no, customer, customer_email, store_code, po_no, order_date) "
                   "VALUES (?,?,?,?,?,?)", (order_no, CLIENT[1], CLIENT[2], store, po, PO_DATE))
        for c, (q_po, q_amis, _) in s["lines"].items():
            sku, name, _, price = ITEMS[c]
            db.execute("INSERT INTO portal_lines VALUES (?,?,?,?,?)", (po, c, name, q_po, price))
            db.execute("INSERT INTO amis_lines VALUES (?,?,?,?,?)",
                       (order_no, sku, name, q_amis, s.get("amis_price", {}).get(c, price)))

        so_phieu = f"52098{i:05d}"
        recv = {c: v[2] for c, v in s["lines"].items()}
        pages = s.get("pages") or [list(s["lines"])]
        seal = s.get("seal", {"signature": True})
        for z_i, z in enumerate(s["sends"]):
            files = []
            for p_i, codes in enumerate(pages, start=1):
                fname = f"{s['id']}_{z_i}_p{p_i}.png"
                render_phieu(so_phieu, po, store, codes, recv, p_i, len(pages),
                             seal if p_i == len(pages) else None, z.get("blurry", False)).save(INBOX / fname)
                (DATA / "truth" / f"{fname}.json").write_text(json.dumps(
                    truth_for(so_phieu, po, store, codes, recv, p_i, len(pages), seal, z.get("blurry", False)),
                    ensure_ascii=False, indent=1), encoding="utf-8")
                files.append(fname)
            t = T0 + timedelta(minutes=z["t"])
            add_msg(t, z["sender"], z["caption"], files)
            if z.get("caption_after_s"):
                add_msg(t + timedelta(seconds=z["caption_after_s"]), z["sender"], f"{store}-10/12", [])

    for e in EXTRA_IMAGES:
        fname = f"{e['id']}.png"
        (render_truck() if e["kind"] == "truck" else render_return_slip()).save(INBOX / fname)
        doc = "NON_DOCUMENT" if e["kind"] == "truck" else "OTHER_DOCUMENT"
        (DATA / "truth" / f"{fname}.json").write_text(json.dumps(
            {"document_type": doc, "is_blurry_or_cropped": False, "overall_confidence": 0.95,
             "line_items": [], "seal": None, "notes": e["note"]}, ensure_ascii=False), encoding="utf-8")
        add_msg(T0 + timedelta(minutes=e["t"]), e["sender"], e["text"], [fname])

    write_truth_index()
    for m in sorted(msgs, key=lambda m: m[2]):
        write_inbox_msg(*m)
    db.commit()

    with open(MASTER / "items.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fm_code", "amis_sku", "name", "unit"])
        for c, (sku, name, unit, _) in ITEMS.items():
            w.writerow([c, sku, name, unit])
    with open(MASTER / "stores_drive.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["store_code", "client_code", "name", "responsible_email"])
        for c, (name, _, email) in STORES.items():
            w.writerow([c, CLIENT[0], name, email])
    with open(MASTER / "clients.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["code", "name", "invoice_email", "term_days", "due_basis"])
        w.writerow(CLIENT)
    (DATA / "scenarios.json").write_text(json.dumps(
        [{"id": s["id"], "po": s["po"], "note": s["note"]} for s in SCENARIOS] +
        [{"id": e["id"], "po": None, "note": e["note"]} for e in EXTRA_IMAGES], ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"OK: {len(SCENARIOS)} PO, {len(msgs)} tin gửi ảnh, {len(list(INBOX.glob('*.png')))} ảnh -> {DATA}")


if __name__ == "__main__":
    main()
