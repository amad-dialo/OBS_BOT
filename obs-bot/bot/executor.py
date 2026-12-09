"""Executor: chạy các việc ĐÃ DUYỆT, đúng thứ tự: sửa AMIS -> xuất hoá đơn -> email hoá đơn -> email phiếu.
Cảnh báo nội bộ (alert_obs, HOLD) gửi kế toán luôn, không cần duyệt.

Chống xuất hoá đơn 2 lần — 3 lớp:
  1. approvals.idempotency_key 'issue_invoice:<PO>' là UNIQUE
  2. bảng invoices: po_no UNIQUE; đã có -> bỏ qua
  3. trước khi bấm nút, đọc lại trang AMIS: đơn đã có hoá đơn -> ghi nhận, KHÔNG bấm
"""
import json
from datetime import date

from bot import mailer
from bot.browser import browser_page, login_amis
from bot.config import AMIS_URL
from bot.db import audit, connect
from bot.scrape_amis import read_order, save_order

ACTOR = "bot:executor"
ORDER = {"correct_amis_order": 0, "issue_invoice": 1, "send_invoice_email": 2, "send_phieu_email": 3}


def _done(cur, aid, error=None):
    cur.execute("UPDATE approvals SET status=%s, executed_at=now(), error=%s WHERE id=%s",
                ("failed" if error else "executed", error, aid))
    audit(cur, ACTOR, "failed" if error else "executed", "approvals", aid, {"error": error} if error else None)


def correct_amis(cur, page, p):
    login_amis(page)
    page.goto(f"{AMIS_URL}/order/{p['amis_order_no']}")
    for c in p["corrections"]:
        cur.execute("SELECT sku FROM items WHERE fm_code=%s", (c["item_code"],))
        page.fill(f"input[name=qty_{cur.fetchone()['sku']}]", str(c["new"]))
    page.click("#save")
    page.wait_for_selector("#saved")
    o = read_order(page, p["amis_order_no"])     # đọc lại để chắc chắn đã lưu
    save_order(cur, o)
    return f"sửa {len(p['corrections'])} dòng"


def issue_invoice(cur, page, p):
    cur.execute("SELECT invoice_no FROM invoices WHERE po_no=%s", (p["po_no"],))
    if (r := cur.fetchone()):
        return f"đã có {r['invoice_no']} (bỏ qua)"
    cur.execute("""SELECT 1 FROM approvals WHERE kind='correct_amis_order' AND payload->>'amis_order_no'=%s
                   AND status IN ('pending','approved')""", (p["amis_order_no"],))
    if cur.fetchone():
        raise RuntimeError("còn lệnh sửa AMIS chưa chạy")
    login_amis(page)
    before = read_order(page, p["amis_order_no"])
    total = sum(l["qty"] * l["price"] for l in before["lines"])
    if abs(total - float(p["total"])) > 1:
        raise RuntimeError(f"tổng AMIS {total:,.0f} khác lúc duyệt {float(p['total']):,.0f} -> chạy lại R2")
    if before["invoices"]:
        inv = before["invoices"][0]                  # lớp 3: AMIS đã có HĐ -> không bấm nữa
    else:
        page.click("#issue-invoice")
        inv = read_order(page, p["amis_order_no"])["invoices"][-1]
    cur.execute("""INSERT INTO invoices (invoice_no, po_no, client_id, store_code, order_date, issue_date, amount, status)
                   VALUES (%s,%s,(SELECT client_id FROM stores WHERE store_code=%s),%s,%s,%s,%s,'issued')""",
                (inv, p["po_no"], before["store"], before["store"], before["order_date"], date.today(), total))
    return inv


def send_invoice_email(cur, p):
    cur.execute("SELECT * FROM invoices WHERE po_no=%s", (p["po_no"],))
    inv = cur.fetchone()
    if not inv:
        raise RuntimeError("chưa có hoá đơn")
    if not p.get("to"):
        raise RuntimeError("thiếu email khách")
    return mailer.send(cur, key=f"invoice_email:{p['po_no']}", kind="invoice", to=p["to"],
                       subject=f"Hoá đơn {inv['invoice_no']} - PO {p['po_no']}",
                       body=f"Kính gửi FreshMart+,\nOBS gửi hoá đơn {inv['invoice_no']} cho PO {p['po_no']}, "
                            f"số tiền {inv['amount']:,.0f}đ.\nTrân trọng.", actor=ACTOR)


def send_phieu_email(cur, p):
    if not p.get("to"):
        raise RuntimeError("thiếu email người phụ trách (file Excel Drive)")
    return mailer.send(cur, key=f"phieu_email:{p['phieu_no']}", kind="sealed_phieu", to=p["to"],
                       subject=f"Phiếu nhập kho {p['phieu_no']} đã đóng dấu - PO {p['po_no']}",
                       body="Gửi anh/chị phiếu nhập kho đã có dấu ĐÃ NHẬN HÀNG (đính kèm).",
                       attachment=p.get("attachment_pdf"), actor=ACTOR)


def notify_internal(cur):
    """Cảnh báo cho kế toán: thiếu dấu (alert_obs) và HOLD cần quyết định."""
    cur.execute("SELECT * FROM approvals WHERE status='pending' AND kind IN ('alert_obs','hold_decision')")
    for a in cur.fetchall():
        p = a["payload"]
        if a["kind"] == "alert_obs":
            mailer.send(cur, key=a["idempotency_key"], kind="alert", to=p.get("to") or mailer.ACCOUNTANT,
                        subject=f"[OBS bot] Phiếu {p['phieu_no']} {p['reason']} - không gửi FreshMart+",
                        body=f"Phiếu {p['phieu_no']} (PO {p['po_no']}): {p['reason']}. Liên hệ giao hàng/cửa hàng để đóng dấu.",
                        actor=ACTOR)
            _done(cur, a["id"])
        else:
            mailer.send(cur, key=f"notify:{a['idempotency_key']}", kind="alert", to=mailer.ACCOUNTANT,
                        subject=f"[OBS bot] HOLD PO {p['po_no']} - cần quyết định",
                        body="Lý do:\n- " + "\n- ".join(p["reasons"]) + "\n\nDuyệt bằng: python -m bot.approve list",
                        actor=ACTOR)


def run():
    with connect() as conn, conn.cursor() as cur:
        notify_internal(cur)
        cur.execute("SELECT * FROM approvals WHERE status='approved' AND kind = ANY(%s)", (list(ORDER),))
        todo = sorted(cur.fetchall(), key=lambda a: (ORDER[a["kind"]], a["id"]))
    if not todo:
        print("executor: không có việc đã duyệt"); return
    with browser_page() as page:
        for a in todo:
            with connect() as conn, conn.cursor() as cur:   # mỗi việc 1 transaction: lỗi việc này không hỏng việc khác
                try:
                    p, k = a["payload"], a["kind"]
                    out = (correct_amis(cur, page, p) if k == "correct_amis_order" else
                           issue_invoice(cur, page, p) if k == "issue_invoice" else
                           send_invoice_email(cur, p) if k == "send_invoice_email" else send_phieu_email(cur, p))
                    _done(cur, a["id"])
                    print(f"  ✓ #{a['id']} {k:20} {out}")
                except Exception as e:
                    conn.rollback()
                    _done(cur, a["id"], str(e))
                    conn.commit()
                    print(f"  ✗ #{a['id']} {a['kind']:20} {e}")


if __name__ == "__main__":
    run()
