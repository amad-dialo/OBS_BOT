"""R2 runner: đọc 3 nguồn từ Postgres -> match_po() -> ghi match_results + approvals + audit_log.

Chạy:  DATABASE_URL=postgresql://... python r2/run_r2.py [--po 4204008914] [--dry-run]

Hợp đồng với R1 (R1 phải ghi các bảng này):
  zalo_messages(image_path)  ->  phieu(phieu_no, store_code, delivery_date, has_seal, seal_has_signature,
  review_reasons, extraction->'po_numbers')  ->  phieu_lines(item_code, item_text, qty_received, ...)
Liên kết phiếu <-> PO nằm ở phieu_po_links; nếu R1 chưa tạo, runner tự tạo từ số PO in trên phiếu.

Runner KHÔNG tự xuất hoá đơn / gửi email: chỉ tạo dòng approvals 'pending'. Người duyệt trên dashboard,
sau đó 1 executor riêng (Playwright AMIS + gửi mail) chạy các dòng 'approved'.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).parent))
from match import AmisOrder, Line, Phieu, PortalPO, load_rules, match_po, plan_actions  # noqa: E402

ACTOR = "bot:R2"


def link_phieu_to_po(cur) -> None:
    """Tạo link phiếu<->PO từ số PO in trên phiếu (nếu R1 chưa làm)."""
    cur.execute("""
        INSERT INTO phieu_po_links (phieu_id, po_no, link_source)
        SELECT p.id, po_no, 'printed_on_phieu'
        FROM phieu p, jsonb_array_elements_text(p.extraction->'po_numbers') AS po_no
        WHERE p.status <> 'rejected'
        ON CONFLICT DO NOTHING""")


def pos_to_check(cur, only: str | None) -> list[str]:
    if only:
        return [only]
    cur.execute("""
        SELECT DISTINCT l.po_no FROM phieu_po_links l
        LEFT JOIN invoices i ON i.po_no = l.po_no
        WHERE i.id IS NULL ORDER BY 1""")
    return [r["po_no"] for r in cur.fetchall()]


def load_po(cur, po_no: str) -> tuple[PortalPO | None, list[AmisOrder], list[Phieu], dict]:
    cur.execute("SELECT * FROM portal_pos WHERE po_no=%s", (po_no,))
    po_row = cur.fetchone()
    po = None
    if po_row:
        cur.execute("SELECT * FROM portal_po_lines WHERE po_id=%s", (po_row["id"],))
        po = PortalPO(po_no, po_row["store_code"], po_row["po_date"],
                      [Line(l["item_code"], l["item_text"], float(l["qty"]), _f(l["unit_price"]))
                       for l in cur.fetchall()])

    cur.execute("SELECT * FROM amis_orders WHERE po_no=%s", (po_no,))
    amis = []
    for o in cur.fetchall():
        # Map mã AMIS -> mã FreshMart+ qua bảng items
        cur.execute("""SELECT l.*, i.fm_code FROM amis_order_lines l
                       LEFT JOIN items i ON i.id = l.item_id OR (l.item_id IS NULL AND i.sku = l.item_sku)
                       WHERE l.order_id=%s""", (o["id"],))
        amis.append(AmisOrder(o["amis_order_no"], o["store_code"], o["order_date"],
                              [Line(l["fm_code"], l["item_text"], float(l["qty"]), _f(l["unit_price"]))
                               for l in cur.fetchall()]))

    cur.execute("""SELECT p.*, z.image_path FROM phieu p
                   JOIN phieu_po_links k ON k.phieu_id = p.id
                   JOIN zalo_messages z ON z.id = p.zalo_message_id
                   WHERE k.po_no=%s AND p.status <> 'rejected'""", (po_no,))
    phieus = []
    for p in cur.fetchall():
        cur.execute("SELECT * FROM phieu_lines WHERE phieu_id=%s", (p["id"],))
        rows = cur.fetchall()
        ex_lines = {l.get("item_code"): l for l in p["extraction"].get("lines", [])}
        # Người đã 'confirmed' phiếu -> bỏ các lý do review của R1
        reasons = [] if p["status"] == "confirmed" else list(p["review_reasons"])
        phieus.append(Phieu(p["phieu_no"] or f"id{p['id']}", p["store_code"], p["delivery_date"], reasons,
                            bool(p["has_seal"]), bool(p["seal_has_signature"]),
                            [Line(l["item_code"], l["item_text"], _f(l["qty_received"]),
                                  unclear=p["status"] != "confirmed" and bool(ex_lines.get(l["item_code"], {}).get("unclear")))
                             for l in rows], p["image_path"]))

    store = po.store_code if po else None
    cur.execute("""SELECT s.responsible_email, c.invoice_email FROM stores s
                   JOIN clients c ON c.id = s.client_id WHERE s.store_code=%s""", (store,))
    emails = cur.fetchone() or {}
    return po, amis, phieus, emails


def _f(x):
    return None if x is None else float(x)


def make_phieu_pdf(image_path: str | None) -> str | None:
    """Ảnh phiếu -> PDF (để gửi FreshMart+). Trả đường dẫn PDF."""
    if not image_path or not Path(image_path).exists():
        return None
    from PIL import Image
    out = str(Path(image_path).with_suffix(".pdf"))
    Image.open(image_path).convert("RGB").save(out, "PDF", resolution=150)
    return out


def run(dsn: str, only: str | None, dry: bool) -> None:
    rules = load_rules()
    with psycopg.connect(dsn, row_factory=dict_row) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO job_runs (routine) VALUES ('R2') RETURNING id")
        job_id = cur.fetchone()["id"]
        stats = {}
        try:
            link_phieu_to_po(cur)
            for po_no in pos_to_check(cur, only):
                po, amis, phieus, emails = load_po(cur, po_no)
                if po is None:
                    res_outcome, reasons = "WAITING", ["PO_NOT_SCRAPED_YET"]
                    print(po_no, res_outcome, reasons)
                    stats[res_outcome] = stats.get(res_outcome, 0) + 1
                    continue
                res = match_po(po, amis, phieus, rules)
                acts = plan_actions(res, phieus, client_email=emails.get("invoice_email"),
                                    store_email=emails.get("responsible_email"), rules=rules)
                stats[res.outcome] = stats.get(res.outcome, 0) + 1
                print(json.dumps({"po": po_no, "outcome": res.outcome, "reasons": res.reasons,
                                  "actions": [a.idempotency_key for a in acts]}, ensure_ascii=False))
                if dry or res.outcome == "WAITING":
                    continue
                # Chỉ ghi kết quả mới khi khác lần trước (tránh 1 PO có 48 dòng/ngày)
                cur.execute("""SELECT outcome, diffs FROM match_results WHERE po_no=%s
                               ORDER BY run_at DESC LIMIT 1""", (po_no,))
                last = cur.fetchone()
                diffs = res.to_json()
                if not last or last["outcome"] != res.outcome or last["diffs"] != json.loads(json.dumps(diffs, default=str)):
                    cur.execute("INSERT INTO match_results (po_no, outcome, diffs) VALUES (%s,%s,%s)",
                                (po_no, res.outcome, json.dumps(diffs, default=str)))
                # Đề xuất cũ của PO này mà lần chạy này KHÔNG còn đề xuất nữa -> 'superseded' (người duyệt không bấm nhầm)
                keys = [a.idempotency_key for a in acts]
                cur.execute("""UPDATE approvals SET status='superseded', decided_by=%s, decided_at=now()
                               WHERE status='pending' AND payload->>'po_no'=%s AND NOT (idempotency_key = ANY(%s))
                               RETURNING id, idempotency_key""", (ACTOR, po_no, keys))
                for old in cur.fetchall():
                    cur.execute("""INSERT INTO audit_log (actor, action, entity, entity_id, after)
                                   VALUES (%s,'supersede_approval','approvals',%s,%s)""",
                                (ACTOR, str(old["id"]), json.dumps({"key": old["idempotency_key"]})))
                for a in acts:
                    if a.kind == "send_phieu_email":
                        a.payload["attachment_pdf"] = make_phieu_pdf(a.payload.get("image_path"))
                    # Đề xuất từng bị superseded mà nay lại đúng -> mở lại với dữ liệu mới.
                    # Đã approved/executed thì KHÔNG đụng (chống xuất hoá đơn 2 lần).
                    cur.execute("""INSERT INTO approvals (kind, idempotency_key, payload)
                                   VALUES (%s,%s,%s) ON CONFLICT (idempotency_key) DO UPDATE
                                   SET status='pending', payload=EXCLUDED.payload, requested_at=now(),
                                       decided_by=NULL, decided_at=NULL
                                   WHERE approvals.status='superseded' RETURNING id""",
                                (a.kind, a.idempotency_key, json.dumps(a.payload, default=str)))
                    if (row := cur.fetchone()):
                        cur.execute("""INSERT INTO audit_log (actor, action, entity, entity_id, after)
                                       VALUES (%s,'request_approval','approvals',%s,%s)""",
                                    (ACTOR, str(row["id"]), json.dumps(asdict(a), default=str)))
            cur.execute("UPDATE job_runs SET finished_at=now(), status='ok', stats=%s WHERE id=%s",
                        (json.dumps(stats), job_id))
        except Exception as e:
            conn.rollback()
            cur.execute("INSERT INTO job_runs (routine, finished_at, status, error) VALUES ('R2', now(), 'failed', %s)",
                        (repr(e),))
            conn.commit()
            raise


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--po")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    run(os.environ["DATABASE_URL"], args.po, args.dry_run)
