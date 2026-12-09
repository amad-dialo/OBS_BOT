"""Duyệt bằng dòng lệnh (thay cho màn hình dashboard, làm sau).
  python -m bot.approve list                 xem việc chờ duyệt
  python -m bot.approve ok 12 13             duyệt
  python -m bot.approve no 14                từ chối
  python -m bot.approve ok-all               duyệt hết (trừ HOLD)
  python -m bot.approve fix 15               HOLD lệch số lượng -> "Sửa AMIS theo phiếu" (Minh quyết)
"""
import json
import sys

from bot.db import audit, connect

WHO = "minh"


def list_pending(cur):
    cur.execute("SELECT id, kind, idempotency_key, payload FROM approvals WHERE status='pending' ORDER BY id")
    rows = cur.fetchall()
    for r in rows:
        p = r["payload"]
        extra = p.get("reasons") or p.get("total") or p.get("to") or ""
        print(f"#{r['id']:<3} {r['kind']:20} {r['idempotency_key']:40} {extra}")
    return rows


def decide(cur, ids, status, who=WHO):
    for i in ids:
        cur.execute("""UPDATE approvals SET status=%s, decided_by=%s, decided_at=now()
                       WHERE id=%s AND status='pending' RETURNING kind""", (status, who, i))
        if cur.fetchone():
            audit(cur, who, status, "approvals", i)


def fix_from_phieu(cur, hold_id):
    cur.execute("SELECT * FROM approvals WHERE id=%s AND kind='hold_decision' AND status='pending'", (hold_id,))
    h = cur.fetchone()
    if not h:
        return "Không thấy HOLD đang chờ"
    p = h["payload"]
    corr = [{"item_code": l["item_code"], "field": "qty", "old": l["amis"], "new": l["phieu"], "reason": "Minh: theo phiếu"}
            for l in p["lines"] if l["status"] == "HOLD" and l["note"].startswith("QTY_MISMATCH")]
    if not corr:
        return "HOLD này không phải lệch số lượng AMIS -> xử lý tay"
    cur.execute("""INSERT INTO approvals (kind, idempotency_key, payload, status, decided_by, decided_at)
                   VALUES ('correct_amis_order', %s, %s, 'approved', %s, now()) ON CONFLICT DO NOTHING""",
                (f"correct_amis:{p['amis_order_no']}:hold{hold_id}",
                 json.dumps({"amis_order_no": p["amis_order_no"], "po_no": p["po_no"], "corrections": corr}), WHO))
    decide(cur, [hold_id], "approved")
    return f"Đã tạo lệnh sửa AMIS {p['amis_order_no']}: " + ", ".join(f"{c['item_code']} {c['old']:g} → {c['new']:g}" for c in corr)


if __name__ == "__main__":
    cmd, args = (sys.argv[1:] + ["list"])[0], [int(x) for x in sys.argv[2:]]
    with connect() as conn, conn.cursor() as cur:
        if cmd == "list":
            list_pending(cur)
        elif cmd == "ok":
            decide(cur, args, "approved")
        elif cmd == "no":
            decide(cur, args, "rejected")
        elif cmd == "ok-all":
            cur.execute("SELECT id FROM approvals WHERE status='pending' AND kind NOT IN ('hold_decision','alert_obs')")
            decide(cur, [r["id"] for r in cur.fetchall()], "approved")
        elif cmd == "fix":
            print(fix_from_phieu(cur, args[0]))
