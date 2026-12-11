"""Cầu nối R1 (repo OBS_BOT, mỗi ảnh -> 1 R1ExtractionResult) -> bảng phieu / phieu_lines mà R2 đọc.

Việc adapter làm (R1 chỉ nhìn 1 ảnh, không biết các ảnh khác):
  1. Lưu mỗi ảnh vào zalo_messages (chặn trùng theo hash ảnh) + r1_pages (kết quả R1 của ảnh đó).
  2. Gom các trang cùng "Số Phiếu". Chụp lại cùng 1 trang -> chọn ảnh tốt nhất, ảnh kia 'superseded'.
  3. Đủ trang 1..N mới tạo phiếu. Check dấu trên CẢ phiếu (dấu thường chỉ ở trang cuối).
  4. Đổi tên trường + mã lỗi sang chuẩn R2; tự đọc lại số lượng từ raw_quantity (dấu phẩy = nghìn).
  5. Phiếu gửi lại: giống hệt -> bỏ qua; khác -> cập nhật và bắt người xem (trừ khi người đã xác nhận).

Chạy (kết quả từ scripts/test_extract.py --out bên repo R1):
    DATABASE_URL=... python adapter/r1_adapter.py result.json [result2.json ...]
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

ACTOR = "bot:R1-adapter"

# ---------------- Đọc số lượng (Minh chốt 2026-12-09: dấu phẩy là dấu NGHÌN) ----------------


def parse_qty(raw: str | None) -> Decimal | None:
    """'8,450' -> 8450 ; '1.250' -> 1250 ; '1.250.000' -> 1250000 ; '1,250.5' -> 1250.5"""
    if not raw:
        return None
    s = raw.strip().replace(" ", "")
    if not s:
        return None
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", s):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    elif not re.fullmatch(r"\d+(?:\.\d{1,2})?", s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def norm_po(po: str | None) -> str | None:
    if not po:
        return None
    d = re.sub(r"\D", "", po)
    return d.lstrip("0") or d or None


# ---------------- Chọn trang & gom phiếu (logic thuần, test được) ----------------

STATUS_RANK = {
    "extracted": 0,
    "ACCEPT": 0,
    "FLAG_NO_SEAL": 1,
    "needs_review": 2,
    "HOLD_REVIEW": 2,
    "rejected": 9,
    "IGNORED": 9,
}
SEAL_CODES = {
    "FLAG_NO_SEAL",
    "SEAL_MISSING",
    "SEAL_TEXT_MISMATCH",
    "SEAL_NO_SIGNATURE",
    "SEAL_PO_MISMATCH",
    "SEAL_DATE_MISMATCH",
    "SEAL_STORE_MISMATCH",
    "SEAL_LOW_CONFIDENCE",
}
# Mã lỗi R1 -> mã R2 hiểu (R2 coi FLAG_NO_SEAL / SEAL_NO_SIGNATURE là "chỉ về dấu", không chặn hoá đơn)
SEAL_MAP = {"SEAL_MISSING": "FLAG_NO_SEAL", "SEAL_TEXT_MISMATCH": "FLAG_NO_SEAL", "SEAL_NO_SIGNATURE": "SEAL_NO_SIGNATURE"}
SUPPLIER_RE = re.compile(r"ĐẠI DƯƠNG XANH|OCEAN\s*BLUE|\bOBS\b", re.I)


@dataclass
class Page:
    page_id: int                # r1_pages.id
    zalo_message_id: int
    result: dict                # R1ExtractionResult (model_dump mode="json")

    @property
    def raw(self) -> dict:
        return self.result["raw"]

    @property
    def page_no(self) -> int:
        return self.raw.get("page_number") or 1

    @property
    def total(self) -> int:
        return self.raw.get("total_pages") or 1


@dataclass
class Assembled:
    phieu_no: str
    store_code: str | None
    delivery_date: str | None
    delivery_note: str | None
    supplier: str | None
    has_seal: bool
    seal_has_signature: bool
    seal_po_no: str | None
    seal_date: str | None
    caption_store_code: str | None
    caption_date: str | None
    review_reasons: list[str]
    lines: list[dict]
    po_numbers: list[str]
    zalo_message_id: int        # ảnh trang cuối (trang có dấu)
    chosen_page_ids: list[int]
    superseded_page_ids: list[int]
    extraction: dict = field(default_factory=dict)

    def content_hash(self) -> str:
        key = {"lines": self.lines, "seal": [self.has_seal, self.seal_has_signature, self.seal_po_no],
               "po": self.po_numbers, "date": self.delivery_date, "store": self.store_code,
               # Caption + lý do kiểm tra cũng tính: cùng ảnh nhưng caption khác (vd. tin Zalo thật thay tin mock)
               # phải cập nhật phiếu, không được coi là trùng.
               "caption": [self.caption_store_code, self.caption_date],
               "reasons": sorted(r for r in self.review_reasons if r != "RESENT_WITH_CHANGES")}
        return hashlib.sha1(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()


def _page_rank(p: Page) -> tuple[int, int, int]:
    st = p.result.get("status") or p.result.get("triage_action") or ""
    seal_rank = 0 if p.result.get("seal_status") == "VERIFIED" else 1
    return (STATUS_RANK.get(st, 9), seal_rank, -p.page_id)


def pick_pages(pages: list[Page]) -> tuple[dict[int, Page], list[int]]:
    """Mỗi số trang giữ 1 ảnh: status/seal tốt nhất, rồi ảnh mới nhất (page_id lớn hơn)."""
    best: dict[int, Page] = {}
    for p in pages:
        cur = best.get(p.page_no)
        if cur is None or _page_rank(p) < _page_rank(cur):
            best[p.page_no] = p
    chosen = {id(p) for p in best.values()}
    return best, [p.page_id for p in pages if id(p) not in chosen]


def assemble(pages: list[Page]) -> Assembled | None:
    """Trả None nếu chưa đủ trang."""
    best, superseded = pick_pages(pages)
    total = max(p.total for p in best.values())
    if sorted(best) != list(range(1, total + 1)):
        return None
    ordered = [best[i] for i in range(1, total + 1)]
    first, last = ordered[0].raw, ordered[-1].raw
    reasons: list[str] = []

    # Đầu phiếu phải giống nhau giữa các trang
    for k in ("so_don_hang", "store_code", "ngay_thuc_hien"):
        vals = {p.raw.get(k) for p in ordered if p.raw.get(k)}
        if len(vals) > 1:
            reasons.append(f"PAGES_HEADER_MISMATCH {k}={sorted(vals)}")

    # Dấu: xét trên cả phiếu. Trang nào có dấu VERIFIED là đủ; nếu không, lấy trang cuối.
    seal_page = next((p for p in reversed(ordered) if p.result.get("seal_status") == "VERIFIED"), None)
    if seal_page is None:
        seal_page = next((p for p in reversed(ordered) if (p.raw.get("seal") or {}).get("has_seal")), ordered[-1])
    seal = seal_page.raw.get("seal") or {}
    seal_ok = seal_page.result.get("seal_status") == "VERIFIED"

    # Lý do từ R1: bỏ INFO; lỗi dấu chỉ lấy của trang chứa dấu
    for p in ordered:
        for i in p.result.get("issues", []):
            code = i["code"]
            if i["severity"] == "INFO":
                continue
            if code in SEAL_CODES:
                if p is seal_page and not seal_ok:
                    r = SEAL_MAP.get(code, code)
                    if r not in reasons:
                        reasons.append(r)
                continue
            if code not in reasons:
                reasons.append(code)
    if not seal.get("has_seal") and "FLAG_NO_SEAL" not in reasons:
        reasons.append("FLAG_NO_SEAL")

    # Kiểm tra bổ sung nếu R1 chưa tự phát hiện
    if seal.get("stamp_date") and first.get("ngay_thuc_hien") and seal["stamp_date"] != first["ngay_thuc_hien"]:
        if not any(r.startswith("SEAL_DATE_MISMATCH") for r in reasons):
            reasons.append(f"SEAL_DATE_MISMATCH seal={seal['stamp_date']} phieu={first['ngay_thuc_hien']}")
    supplier = first.get("supplier_name")
    if supplier and not SUPPLIER_RE.search(supplier):
        if not any(r.startswith("SUPPLIER_NOT_OBS") for r in reasons):
            reasons.append(f"SUPPLIER_NOT_OBS {supplier!r}")

    # Dòng hàng: nối theo trang, bỏ dòng trùng (stt + mã hàng), tự đọc lại số lượng
    lines, seen = [], set()
    for p in ordered:
        for ln in p.raw.get("line_items", []):
            key = (ln.get("stt"), ln.get("ma_hang"))
            if key in seen:
                continue
            seen.add(key)
            qty = parse_qty(ln.get("raw_quantity"))
            if qty is None:
                reasons.append(f"INVALID_QUANTITY {ln.get('ma_hang')} {ln.get('raw_quantity')!r}")
            r1_qty = next((x.get("quantity") for x in p.result.get("line_items", [])
                           if (x.get("stt"), x.get("ma_hang")) == key), None)
            if qty is not None and r1_qty is not None and Decimal(str(r1_qty)) != qty:
                reasons.append(f"QTY_PARSE_DISAGREE {ln.get('ma_hang')} raw={ln.get('raw_quantity')!r} "
                               f"r1={r1_qty} adapter={qty}")
            lines.append({"item_code": ln.get("ma_hang"), "item_text": ln.get("ten_hang"), "unit": ln.get("uom"),
                          "qty_raw": ln.get("raw_quantity"), "qty_received": str(qty) if qty is not None else None})

    # Chỉ "Số đơn hàng" là PO (Delivery Note không phải PO)
    po = norm_po(first.get("so_don_hang"))
    cap = ordered[0].result.get("caption") or {}
    return Assembled(
        phieu_no=first["so_phieu"], store_code=first.get("store_code"), delivery_date=first.get("ngay_thuc_hien"),
        delivery_note=first.get("delivery_note"), supplier=supplier,
        has_seal=bool(seal.get("has_seal") and seal.get("stamp_text_matched")),
        seal_has_signature=bool(seal.get("has_handwritten_signature")),
        seal_po_no=norm_po(seal.get("stamp_po_number")), seal_date=seal.get("stamp_date"),
        caption_store_code=cap.get("store_code"), caption_date=cap.get("delivery_date"),
        review_reasons=reasons, lines=lines, po_numbers=[po] if po else [],
        zalo_message_id=seal_page.zalo_message_id,
        chosen_page_ids=[p.page_id for p in ordered], superseded_page_ids=superseded,
        extraction={"po_numbers": [po] if po else [], "pages": [p.result for p in ordered]},
    )


# ---------------- Ghi DB ----------------

def page_status(result: dict) -> str:
    doc = result["raw"]["document_type"]
    if doc == "NON_DOCUMENT":
        return "ignored"
    if doc == "OTHER_DOCUMENT" or not result["raw"].get("so_phieu"):
        return "review"          # tài liệu lạ / không đọc được số phiếu -> người xem, không bỏ lặng lẽ
    return "pending"


def ingest(cur, result: dict, image_path: str | None = None, *, caption: str | None = None,
           posted_at=None, sender: str | None = None, zalo_msg_id: str | None = None) -> int | None:
    """Lưu 1 ảnh + kết quả R1. Trả r1_pages.id, hoặc None nếu ảnh này đã nhận rồi."""
    image_path = image_path or result["source_file"]
    data = Path(image_path).read_bytes() if Path(image_path).exists() else json.dumps(result, sort_keys=True).encode()
    sha = hashlib.sha256(data).hexdigest()
    cur.execute("""INSERT INTO zalo_messages (zalo_msg_id, posted_at, sender, caption, image_path, image_sha256)
                   VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
                (zalo_msg_id, posted_at, sender, caption or (result.get("caption") or {}).get("raw_caption"),
                 image_path, sha))
    row = cur.fetchone()
    if not row:
        return None
    raw = result["raw"]
    triage_val = result.get("status") or result.get("triage_action") or "needs_review"
    cur.execute("""INSERT INTO r1_pages (zalo_message_id, so_phieu, page_number, total_pages, triage, status, result)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (row["id"], raw.get("so_phieu"), raw.get("page_number"), raw.get("total_pages"),
                 triage_val, page_status(result), json.dumps(result)))
    return cur.fetchone()["id"]


def assemble_pending(cur) -> list[dict]:
    """Gom mọi số phiếu có trang 'pending'. Trả log từng phiếu."""
    cur.execute("SELECT DISTINCT so_phieu FROM r1_pages WHERE status='pending' AND so_phieu IS NOT NULL")
    log = []
    for (so_phieu,) in [(r["so_phieu"],) for r in cur.fetchall()]:
        cur.execute("""SELECT id, zalo_message_id, result FROM r1_pages
                       WHERE so_phieu=%s AND status IN ('pending','assembled') ORDER BY id""", (so_phieu,))
        pages = [Page(r["id"], r["zalo_message_id"], r["result"]) for r in cur.fetchall()]
        a = assemble(pages)
        if a is None:
            log.append({"phieu": so_phieu, "result": "WAITING_PAGES"})
            continue
        log.append({"phieu": so_phieu, "result": _upsert(cur, a)})
        cur.execute("UPDATE r1_pages SET status='assembled' WHERE id = ANY(%s)", (a.chosen_page_ids,))
        if a.superseded_page_ids:
            cur.execute("UPDATE r1_pages SET status='superseded' WHERE id = ANY(%s)", (a.superseded_page_ids,))
    return log


def _upsert(cur, a: Assembled) -> str:
    h = a.content_hash()
    a.extraction["content_hash"] = h
    cur.execute("SELECT id, status, extraction->>'content_hash' AS h FROM phieu WHERE phieu_no=%s", (a.phieu_no,))
    old = cur.fetchone()
    if old and old["h"] == h:
        return "DUPLICATE_SKIPPED"
    if old and old["status"] in ("confirmed", "rejected"):
        _audit(cur, "resent_after_decision", old["id"], {"new_hash": h})
        return f"RESENT_AFTER_{old['status'].upper()}_NEEDS_HUMAN"
    if old:
        a.review_reasons.append("RESENT_WITH_CHANGES")
    status = "needs_review" if [r for r in a.review_reasons
                                if not r.startswith(("FLAG_NO_SEAL", "SEAL_NO_SIGNATURE"))] else "extracted"
    vals = (a.zalo_message_id, a.delivery_note, a.supplier, a.store_code, a.delivery_date, a.caption_store_code,
            a.caption_date, a.has_seal, a.seal_po_no, a.seal_date, a.seal_has_signature, status,
            a.review_reasons, json.dumps(a.extraction, default=str), a.extraction.get("model") or "r1:" + str(a.extraction["pages"][0].get("model")))
    cols = ("zalo_message_id, delivery_note, supplier, store_code, delivery_date, caption_store_code, caption_date, "
            "has_seal, seal_po_no, seal_date, seal_has_signature, status, review_reasons, extraction, model")
    if old:
        sets = ", ".join(f"{c.strip()}=%s" for c in cols.split(","))
        cur.execute(f"UPDATE phieu SET {sets} WHERE id=%s RETURNING id", (*vals, old["id"]))
        pid = cur.fetchone()["id"]
        cur.execute("DELETE FROM phieu_lines WHERE phieu_id=%s", (pid,))
        cur.execute("DELETE FROM phieu_po_links WHERE phieu_id=%s AND link_source='printed_on_phieu'", (pid,))
    else:
        cur.execute(f"INSERT INTO phieu (phieu_no, {cols}) VALUES (%s{', %s' * len(vals)}) RETURNING id",
                    (a.phieu_no, *vals))
        pid = cur.fetchone()["id"]
    for ln in a.lines:
        cur.execute("""INSERT INTO phieu_lines (phieu_id, item_code, item_text, unit, qty_raw, qty_received)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (pid, ln["item_code"], ln["item_text"], ln["unit"], ln["qty_raw"], ln["qty_received"]))
    for po in a.po_numbers:
        cur.execute("""INSERT INTO phieu_po_links (phieu_id, po_no, link_source) VALUES (%s,%s,'printed_on_phieu')
                       ON CONFLICT DO NOTHING""", (pid, po))
    _audit(cur, "updated" if old else "created", pid, {"status": status, "reasons": a.review_reasons})
    return ("UPDATED" if old else "CREATED") + f" {status}"


def _audit(cur, action: str, pid: int, after: dict) -> None:
    cur.execute("""INSERT INTO audit_log (actor, action, entity, entity_id, after)
                   VALUES (%s,%s,'phieu',%s,%s)""", (ACTOR, action, str(pid), json.dumps(after, default=str)))


if __name__ == "__main__":
    import os

    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn, conn.cursor() as cur:
        for f in sys.argv[1:]:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
            for res in data if isinstance(data, list) else [data]:
                pid = ingest(cur, res)
                print(res["source_file"], "->", "r1_pages", pid if pid else "(ảnh đã nhận, bỏ qua)")
        for row in assemble_pending(cur):
            print(json.dumps(row, ensure_ascii=False))
