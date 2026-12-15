"""Dashboard duyệt cho kế toán / Minh.   Chạy:  python dashboard/app.py   ->  http://127.0.0.1:5050

Trang:
  /            Chờ duyệt: hoá đơn, email (duyệt từng việc hoặc duyệt cả PO)
  /holds       HOLD: lý do + bảng so 3 nguồn; nút "Sửa AMIS theo phiếu" / "Đã xử lý ngoài hệ thống"
  /phieu       Phiếu nhập kho đã đọc (ảnh, dấu, lý do cần xem)
  /po          Trạng thái đối chiếu từng PO + hoá đơn
  /invoices    Hoá đơn & công nợ (hạn thanh toán theo luật từng khách)
  /emails      Hộp thư đã gửi
  /audit       Nhật ký: ai làm gì, lúc nào
Nút "Chạy bot" ở thanh trên: R1 (đọc ảnh phiếu trong inbox), đọc AMIS/portal, R2, executor — chạy đúng các script dòng lệnh.

Dashboard KHÔNG tự làm việc không rút lại được: nó chỉ đổi trạng thái approvals; executor mới bấm AMIS / gửi mail.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from flask import Flask, abort, flash, jsonify, redirect, render_template_string, request, send_file, url_for  # noqa: E402

from bot.approve import decide, fix_from_phieu  # noqa: E402
from bot.db import audit, connect  # noqa: E402

app = Flask(__name__)
app.secret_key = os.environ.get("DASHBOARD_SECRET", "dev-only")
WHO = os.environ.get("DASHBOARD_USER", "minh")

JOBS = {  # nút trên thanh -> lệnh chạy
    "r1": ("R1 · đọc ảnh phiếu", ["-m", "bot.r1_pipeline"]),
    "scrape": ("Đọc AMIS + portal", None),
    "r2": ("R2 · đối chiếu", ["r2/run_r2.py"]),
    "exec": ("Executor · chạy việc đã duyệt", ["-m", "bot.executor"]),
    "r3": ("R3 · bảng kê", ["r3/run_r3.py"]),
}
KIND_VI = {"issue_invoice": "Xuất hoá đơn", "send_invoice_email": "Email hoá đơn → khách",
           "send_phieu_email": "Email phiếu PDF → FreshMart+", "correct_amis_order": "Sửa đơn AMIS",
           "hold_decision": "HOLD", "alert_obs": "Cảnh báo kế toán"}

LAYOUT = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>OBS bot · {{title}}</title>
<style>
body{font-family:-apple-system,system-ui,sans-serif;margin:0;background:#f5f6f8;color:#1d2433}
header{background:#12355b;color:#fff;padding:10px 20px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
header a{color:#cfe0ff;text-decoration:none}header a.on{color:#fff;font-weight:600;border-bottom:2px solid #fff}
header .jobs{margin-left:auto;display:flex;gap:6px}header button{background:#2d5d8f;color:#fff;border:0;padding:6px 10px;border-radius:5px;cursor:pointer}
main{padding:20px;max-width:1200px}.card{background:#fff;border-radius:8px;padding:14px 18px;margin-bottom:14px;box-shadow:0 1px 3px #0001}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #e5e7eb;padding:6px 8px;text-align:left;vertical-align:top;font-size:14px}
th{color:#555;font-weight:600}.num{text-align:right;font-variant-numeric:tabular-nums}
.b{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600}
.MATCH,.executed,.extracted,.paid,.sent,.READY_FOR_R2{background:#dcfce7;color:#166534}
.HOLD,.failed,.needs_review{background:#fee2e2;color:#991b1b}.AUTO_CORRECT,.pending,.approved,.issued{background:#fef3c7;color:#92400e}
.superseded,.rejected,.WAITING{background:#e5e7eb;color:#555}tr.hold td{background:#fff1f2}
.ZALO_LIVE{background:#dbeafe;color:#1d4ed8}.ZALO_MOCK{background:#f3f4f6;color:#4b5563}
.btn{border:0;border-radius:5px;padding:6px 12px;cursor:pointer;font-weight:600}.ok{background:#16a34a;color:#fff}
.no{background:#e5e7eb}.warn{background:#d97706;color:#fff}.flash{background:#eef6ff;border-left:4px solid #2563eb;white-space:pre-wrap;font-family:ui-monospace,monospace;font-size:12px}
.stats{display:flex;gap:12px}.stat{flex:1}.stat b{font-size:26px;display:block}small{color:#666}
</style></head><body>
<header><b>OBS bot</b>
{% for href,label in nav %}<a href="{{href}}" class="{{'on' if href==request.path}}">{{label}}</a>{% endfor %}
<a href="{{mock}}/mock/new" target="_blank" id="new-order">＋ Tạo đơn test</a>
<form class="jobs" method="post" action="/run">{% for k,(label,_) in jobs.items() %}
<button name="job" value="{{k}}" id="run-{{k}}">▶ {{label}}</button>{% endfor %}</form></header>
<main>{% for m in get_flashed_messages() %}<div class="card flash">{{m}}</div>{% endfor %}{{body|safe}}</main>
<script>
(function(){
  let cur = null;
  async function check(){
    try{
      const r = await fetch('/api/version', {cache:'no-store'});
      if(!r.ok) return;
      const d = await r.json();
      if(cur === null){ cur = d.v; }
      else if(d.v !== cur){ location.reload(); }
    }catch(e){}
  }
  setInterval(check, 5000);
  check();
})();
</script>
</body></html>"""

NAV = [("/", "Chờ duyệt"), ("/holds", "HOLD"), ("/phieu", "Phiếu"), ("/po", "PO"), ("/invoices", "Hoá đơn & công nợ"),
       ("/bang-ke", "Bảng kê"), ("/emails", "Email"), ("/audit", "Nhật ký")]


def render(title, body_tpl, **ctx):
    body = render_template_string(body_tpl, **ctx, KIND_VI=KIND_VI, money=lambda x: f"{float(x or 0):,.0f}")
    return render_template_string(LAYOUT, title=title, body=body, nav=NAV, jobs=JOBS,
                                  mock=os.environ.get("MOCK_PUBLIC_URL") or os.environ.get("MOCK_BASE", "http://127.0.0.1:5001"))


def q(sql, args=()):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


# ---------------- Chờ duyệt ----------------
@app.route("/")
def pending():
    rows = q("""SELECT a.*, (SELECT diffs FROM match_results m WHERE m.po_no=a.payload->>'po_no'
                ORDER BY run_at DESC LIMIT 1) AS diffs
                FROM approvals a WHERE status='pending' AND kind NOT IN ('hold_decision','alert_obs')
                ORDER BY payload->>'po_no', id""")
    by_po: dict[str, list] = {}
    for r in rows:
        by_po.setdefault(r["payload"].get("po_no"), []).append(r)
    stats = q("""SELECT (SELECT count(*) FROM approvals WHERE status='pending' AND kind NOT IN ('hold_decision','alert_obs')) p,
                 (SELECT count(*) FROM approvals WHERE status='pending' AND kind='hold_decision') h,
                 (SELECT count(*) FROM approvals WHERE status='approved') a,
                 (SELECT count(*) FROM invoices) i""")[0]
    recent_zalo = q("""SELECT z.id AS zid, z.zalo_msg_id,
                       (z.posted_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS posted_local,
                       z.caption, r.so_phieu, r.status AS page_status, r.triage,
                       p.status AS phieu_status,
                       (SELECT l.po_no FROM phieu_po_links l WHERE l.phieu_id=p.id ORDER BY l.po_no LIMIT 1) AS po_no,
                       (SELECT m.outcome FROM match_results m
                        JOIN phieu_po_links l ON l.po_no=m.po_no
                        WHERE l.phieu_id=p.id ORDER BY m.run_at DESC LIMIT 1) AS outcome
                       FROM zalo_messages z
                       LEFT JOIN r1_pages r ON r.zalo_message_id=z.id
                       LEFT JOIN phieu p ON p.phieu_no=r.so_phieu
                       WHERE z.zalo_msg_id LIKE 'bb_msg_id_%%'
                       ORDER BY z.id DESC LIMIT 5""")
    return render("Chờ duyệt", """
<div class="stats"><div class="card stat"><b id="stat-pending">{{s.p}}</b>việc chờ duyệt</div>
<div class="card stat"><b>{{s.h}}</b>HOLD cần quyết · <a href="/holds">xem</a></div>
<div class="card stat"><b>{{s.a}}</b>đã duyệt, chờ executor</div><div class="card stat"><b>{{s.i}}</b>hoá đơn đã xuất</div></div>
{% if recent_zalo %}<div class="card" id="recent-zalo"><h3 style="margin:0 0 8px">Tin Zalo thật vừa nhận gần đây <small>(tự quét mỗi 30s)</small></h3>
<table><tr><th>Ảnh</th><th>Nhận lúc</th><th>Số phiếu</th><th>PO liên kết</th><th>R1</th><th>R2</th></tr>
{% for z in recent_zalo %}<tr>
<td><a href="/img/{{z.zid}}" target="_blank"><img src="/img/{{z.zid}}" width="60"></a></td>
<td><span class="b ZALO_LIVE">Zalo Live</span><br><small>{{z.posted_local.strftime('%H:%M:%S %d/%m') if z.posted_local else '—'}}</small></td>
<td><a href="/phieu">{{z.so_phieu or 'Chưa đọc được'}}</a>{% if z.caption %}<br><small>caption: {{z.caption}}</small>{% endif %}</td>
<td>{% if z.po_no %}{% if z.outcome=='HOLD' %}<a href="/holds#hold-{{z.po_no}}">{{z.po_no}} (xem HOLD)</a>{% elif z.po_no in by_po %}<a href="#po-{{z.po_no}}">{{z.po_no}} (chờ duyệt)</a>{% else %}<a href="/po">{{z.po_no}}</a>{% endif %}{% else %}—{% endif %}</td>
<td><span class="b {{z.phieu_status or z.triage or 'WAITING'}}">{{z.phieu_status or z.triage or z.page_status or '—'}}</span></td>
<td>{% if z.outcome %}<span class="b {{z.outcome}}">{{z.outcome}}</span>{% else %}<small>chờ PO/R2</small>{% endif %}</td>
</tr>{% endfor %}</table></div>{% endif %}
{% if not by_po %}<div class="card">Không có việc chờ duyệt. Bấm ▶ R2 sau khi có dữ liệu mới.</div>{% endif %}
{% for po, items in by_po.items() %}<div class="card" id="po-{{po}}">
<form method="post" action="/decide" style="float:right">{% for a in items %}<input type="hidden" name="id" value="{{a.id}}">{% endfor %}
<button class="btn ok" name="status" value="approved" id="approve-po-{{po}}">Duyệt cả PO</button></form>
<h3 style="margin:0 0 6px">PO {{po}} {% set d=items[0].diffs %}{% if d %}<span class="b {{d.outcome}}">{{d.outcome}}</span>
<small>đơn AMIS {{d.amis_order_no}} · tổng HĐ {{money(d.invoice_total)}}đ</small>{% endif %}</h3>
{% if items[0].diffs %}<table><tr><th>Mã</th><th>Hàng</th><th class="num">AMIS</th><th class="num">PO</th><th class="num">Phiếu</th>
<th class="num">Lên HĐ</th><th class="num">Đơn giá</th></tr>{% for l in items[0].diffs.lines %}<tr><td>{{l.item_code}}</td>
<td>{{l.item_text}}</td><td class="num">{{money(l.amis)}}</td><td class="num">{{money(l.portal)}}</td><td class="num">{{money(l.phieu)}}</td>
<td class="num"><b>{{money(l.bill_qty)}}</b></td><td class="num">{{money(l.unit_price)}}</td></tr>{% endfor %}</table>{% endif %}
<table style="margin-top:8px">{% for a in items %}<tr><td width="230">{{KIND_VI[a.kind]}}</td><td><small>{{a.idempotency_key}}</small>
{% if a.payload.to %} → {{a.payload.to}}{% endif %}{% if a.payload.missing_to %} <span class="b HOLD">thiếu email</span>{% endif %}</td>
<td width="180"><form method="post" action="/decide"><input type="hidden" name="id" value="{{a.id}}">
<button class="btn ok" name="status" value="approved">Duyệt</button> <button class="btn no" name="status" value="rejected">Từ chối</button></form></td></tr>{% endfor %}</table>
</div>{% endfor %}""", by_po=by_po, s=stats, recent_zalo=recent_zalo)


@app.post("/decide")
def do_decide():
    ids = [int(i) for i in request.form.getlist("id")]
    status = request.form["status"]
    with connect() as conn, conn.cursor() as cur:
        decide(cur, ids, status, who=WHO)
    flash(f"{'Đã duyệt' if status == 'approved' else 'Đã từ chối'} {len(ids)} việc. Bấm ▶ Executor để thực hiện.")
    return redirect(request.referrer or "/")


# ---------------- HOLD ----------------
@app.route("/holds")
def holds():
    rows = q("SELECT * FROM approvals WHERE kind='hold_decision' AND status='pending' ORDER BY id")
    for h in rows:  # chỉ cho "Sửa AMIS theo phiếu" khi AMIS là nguồn lệch duy nhất
        h["can_fix"] = any(l["status"] == "HOLD" and l["note"].startswith("QTY_MISMATCH") for l in h["payload"]["lines"])
    return render("HOLD", """
{% if not rows %}<div class="card">Không có HOLD nào. 🎉</div>{% endif %}
{% for h in rows %}{% set p=h.payload %}<div class="card" id="hold-{{p.po_no}}"><h3 style="margin:0">PO {{p.po_no}} <span class="b HOLD">HOLD</span>
<small>đơn AMIS {{p.amis_order_no}}</small></h3><ul>{% for r in p.reasons %}<li>{{r}}</li>{% endfor %}</ul>
<table><tr><th>Mã</th><th>Hàng</th><th class="num">AMIS</th><th class="num">PO</th><th class="num">Phiếu</th><th>Ghi chú</th></tr>
{% for l in p.lines %}<tr class="{{'hold' if l.status=='HOLD'}}"><td>{{l.item_code}}</td><td>{{l.item_text}}</td>
<td class="num">{{money(l.amis)}}</td><td class="num">{{money(l.portal)}}</td><td class="num">{{money(l.phieu)}}</td><td>{{l.note}}</td></tr>{% endfor %}</table>
<p><form method="post" action="/holds/{{h.id}}" style="display:inline">
{% if h.can_fix %}
<button class="btn warn" name="action" value="fix" id="fix-{{p.po_no}}">Sửa AMIS theo phiếu</button>{% endif %}
<button class="btn no" name="action" value="done" id="done-{{p.po_no}}">Đã xử lý ngoài hệ thống</button></form>
<small> · Giao thiếu / lệch giá: liên hệ ops / FreshMart+, sửa nguồn sai, rồi bấm ▶ đọc lại + ▶ R2.</small></p></div>{% endfor %}""",
                  rows=rows)


@app.post("/holds/<int:hid>")
def hold_action(hid):
    with connect() as conn, conn.cursor() as cur:
        if request.form["action"] == "fix":
            flash(fix_from_phieu(cur, hid) + "\nBấm ▶ Executor để sửa trên AMIS, rồi ▶ R2.")
        else:
            decide(cur, [hid], "rejected", who=WHO)
            audit(cur, WHO, "hold_handled_outside", "approvals", hid)
            flash("Đã đánh dấu HOLD là xử lý ngoài hệ thống.")
    return redirect("/holds")


# ---------------- Phiếu ----------------
@app.route("/phieu")
def phieu():
    rows = q("""SELECT p.*, z.id AS zid, z.zalo_msg_id, z.caption,
                (z.posted_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS posted_local,
                (SELECT string_agg(item_code || ' × ' || qty_received::float, ', ') FROM phieu_lines l WHERE l.phieu_id=p.id) AS lines,
                (SELECT string_agg(po_no, ', ' ORDER BY po_no) FROM phieu_po_links k WHERE k.phieu_id=p.id) AS po_list
                FROM phieu p JOIN zalo_messages z ON z.id=p.zalo_message_id
                ORDER BY z.id DESC, p.id DESC""")
    other = q("""SELECT r.status, r.triage, z.id AS zid, z.zalo_msg_id, z.caption,
                 (z.posted_at AT TIME ZONE 'Asia/Ho_Chi_Minh') AS posted_local
                 FROM r1_pages r
                 JOIN zalo_messages z ON z.id=r.zalo_message_id
                 WHERE r.status IN ('review','ignored') ORDER BY z.id DESC""")
    return render("Phiếu", """<div class="card"><h3 style="margin-top:0">Phiếu nhập kho <small>(mới nhất lên đầu)</small></h3><table>
<tr><th>Ảnh</th><th>Nguồn</th><th>Số phiếu / PO</th><th>Cửa hàng</th><th>Ngày</th><th>Dấu</th><th>Hàng (mã × SL)</th><th>Trạng thái</th></tr>
{% for p in rows %}<tr><td><a href="/img/{{p.zid}}" target="_blank"><img src="/img/{{p.zid}}" width="90"></a></td>
<td>{% if (p.zalo_msg_id or '').startswith('bb_msg_id_') %}<span class="b ZALO_LIVE">Zalo Live</span>{% else %}<span class="b ZALO_MOCK">Mock</span>{% endif %}
<br><small>{{p.posted_local.strftime('%H:%M:%S %d/%m') if p.posted_local else '—'}}</small></td>
<td><b>{{p.phieu_no}}</b><br><small>PO: {{p.po_list or '—'}}</small><br><small>caption: {{p.caption or '—'}}</small></td><td>{{p.store_code}}</td><td>{{p.delivery_date}}</td>
<td>{% if p.has_seal and p.seal_has_signature %}<span class="b MATCH">ĐÃ NHẬN HÀNG</span>{% else %}<span class="b HOLD">thiếu dấu/chữ ký</span>{% endif %}</td>
<td><small>{{p.lines}}</small></td><td><span class="b {{p.status}}">{{p.status}}</span>{% for r in p.review_reasons %}<br><small>{{r}}</small>{% endfor %}</td></tr>{% endfor %}
</table></div><div class="card"><h3 style="margin-top:0">Ảnh không phải phiếu / cần người xem</h3><table>
{% for o in other %}<tr><td><a href="/img/{{o.zid}}" target="_blank"><img src="/img/{{o.zid}}" width="90"></a></td>
<td>{% if (o.zalo_msg_id or '').startswith('bb_msg_id_') %}<span class="b ZALO_LIVE">Zalo Live</span>{% else %}<span class="b ZALO_MOCK">Mock</span>{% endif %}</td>
<td>{{o.caption or '—'}}</td>
<td>{{o.posted_local.strftime('%H:%M:%S %d/%m') if o.posted_local else '—'}}</td><td><span class="b {{'WAITING' if o.status=='ignored' else 'HOLD'}}">{{o.triage}}</span></td></tr>{% endfor %}</table></div>""",
                  rows=rows, other=other)


@app.route("/img/<int:zid>")
def img(zid):
    r = q("SELECT image_path FROM zalo_messages WHERE id=%s", (zid,))
    if not r or not Path(r[0]["image_path"]).exists():
        abort(404)
    return send_file(r[0]["image_path"])


# ---------------- PO ----------------
@app.route("/po")
def po():
    rows = q("""SELECT p.po_no, p.store_code, p.po_date, m.outcome, m.diffs->'reasons' AS reasons, m.run_at,
                i.invoice_no, i.amount, (SELECT string_agg(ph.phieu_no, ', ') FROM phieu_po_links k JOIN phieu ph ON ph.id=k.phieu_id
                WHERE k.po_no=p.po_no) AS phieu
                FROM portal_pos p
                LEFT JOIN LATERAL (SELECT * FROM match_results WHERE po_no=p.po_no ORDER BY run_at DESC LIMIT 1) m ON true
                LEFT JOIN invoices i ON i.po_no=p.po_no ORDER BY p.po_no""")
    return render("PO", """<div class="card"><table><tr><th>PO</th><th>Cửa hàng</th><th>Phiếu</th><th>Đối chiếu</th><th>Lý do</th><th>Hoá đơn</th></tr>
{% for r in rows %}<tr><td>{{r.po_no}}<br><small>{{r.po_date}}</small></td><td>{{r.store_code}}</td><td>{{r.phieu or '—'}}</td>
<td><span class="b {{r.outcome or 'WAITING'}}">{{r.outcome or 'chưa có phiếu'}}</span></td>
<td><small>{{(r.reasons or [])|join('; ')}}</small></td><td>{{r.invoice_no or '—'}}{% if r.amount %}<br><small>{{money(r.amount)}}đ</small>{% endif %}</td></tr>{% endfor %}
</table></div>""", rows=rows)


# ---------------- Hoá đơn & công nợ ----------------
@app.route("/invoices")
def invoices():
    rows = q("""SELECT c.*, (c.due_date - current_date) AS days_left FROM cong_no c ORDER BY due_date, invoice_no""")
    total = sum(float(r["outstanding"]) for r in rows)
    return render("Hoá đơn", """<div class="card"><h3 style="margin-top:0">Công nợ phải thu: {{money(total)}}đ</h3>
<small>Hạn = ngày gốc + số ngày nợ (ngày gốc = ngày đặt hàng hoặc cuối tháng, theo từng khách). R4 sẽ nhắc nợ quá hạn mỗi sáng.</small>
<table><tr><th>Hoá đơn</th><th>PO</th><th>Khách</th><th>Cửa hàng</th><th>Ngày đơn</th><th>Hạn</th><th class="num">Còn nợ</th></tr>
{% for r in rows %}<tr><td>{{r.invoice_no}}</td><td>{{r.po_no}}</td><td>{{r.client_name}}</td><td>{{r.store_code}}</td><td>{{r.order_date}}</td>
<td>{{r.due_date}} <span class="b {{'HOLD' if r.days_left < 0 else 'pending' if r.days_left < 7 else 'MATCH'}}">
{{'quá hạn %d ngày'|format(-r.days_left) if r.days_left < 0 else 'còn %d ngày'|format(r.days_left)}}</span></td>
<td class="num">{{money(r.outstanding)}}</td></tr>{% endfor %}</table></div>""", rows=rows, total=total)


# ---------------- Bảng kê (R3) ----------------
@app.route("/bang-ke")
def bang_ke():
    rows = q("SELECT * FROM bang_ke ORDER BY id DESC")
    return render("Bảng kê", """<div class="card"><h3 style="margin-top:0">Bảng kê thanh toán FreshMart+</h3>
<small>R3 đọc email bảng kê (file Excel), so từng dòng với hoá đơn OBS đã xuất và gửi báo cáo cho kế toán OBS.
Tạo bảng kê giả: <a href="{{mock}}/mock/bang-ke" target="_blank">{{mock}}/mock/bang-ke</a>, rồi bấm ▶ R3.</small></div>
{% if not rows %}<div class="card">Chưa có bảng kê nào.</div>{% endif %}
{% for b in rows %}{% set r = b.report or {} %}<div class="card" id="bk-{{b.id}}">
<h3 style="margin:0 0 6px">Bảng kê #{{b.id}} · nhận {{b.received_at.strftime('%H:%M %d/%m/%Y')}}
{% if r.error %}<span class="b HOLD">LỖI</span>{% elif r.ok %}<span class="b MATCH">KHỚP HẾT</span>{% else %}<span class="b HOLD">CÓ CHÊNH LỆCH</span>{% endif %}</h3>
<small>{{r.subject}} · từ {{r['from']}}</small>
{% if r.error %}<p style="color:#991b1b">{{r.error}}</p>{% else %}
<p>{{r.counts.lines}} dòng · khớp <b>{{r.counts.matched}}</b> · lệch tiền <b>{{r.counts.amount_diff}}</b> · thừa <b>{{r.counts.extra}}</b>
· thiếu <b>{{r.counts.missing}}</b> · trùng <b>{{r.counts.duplicates}}</b> · không đọc được <b>{{r.counts.unreadable}}</b>
· tổng bảng kê <b>{{money(r.total_bang_ke)}}đ</b></p>
{% if r.amount_diff %}<h4>Lệch tiền</h4><table><tr><th>Số HĐ</th><th>PO</th><th class="num">Bảng kê</th><th class="num">OBS</th><th class="num">Chênh</th></tr>
{% for x in r.amount_diff %}<tr class="hold"><td>{{x.invoice_no}}</td><td>{{x.po_no}}</td><td class="num">{{money(x.bang_ke)}}</td><td class="num">{{money(x.obs)}}</td><td class="num">{{money(x.diff)}}</td></tr>{% endfor %}</table>{% endif %}
{% if r.missing %}<h4>Thiếu — OBS đã xuất, chưa thanh toán, không có trong bảng kê</h4><table><tr><th>Số HĐ</th><th>PO</th><th>Cửa hàng</th><th>Ngày xuất</th><th class="num">Số tiền</th></tr>
{% for x in r.missing %}<tr class="hold"><td>{{x.invoice_no}}</td><td>{{x.po_no}}</td><td>{{x.store_code}}</td><td>{{x.issue_date}}</td><td class="num">{{money(x.amount)}}</td></tr>{% endfor %}</table>{% endif %}
{% if r.extra %}<h4>Thừa — bảng kê có, không khớp hoá đơn OBS đang nợ</h4><table><tr><th>Dòng</th><th>Số HĐ</th><th class="num">Số tiền</th><th>Lý do</th></tr>
{% for x in r.extra %}<tr class="hold"><td>{{x.row}}</td><td>{{x.invoice_no}}</td><td class="num">{{money(x.amount)}}</td><td>{{x.reason}}</td></tr>{% endfor %}</table>{% endif %}
{% if r.duplicates %}<h4>Trùng dòng</h4><table><tr><th>Số HĐ</th><th>Các dòng</th></tr>
{% for x in r.duplicates %}<tr class="hold"><td>{{x.invoice_no}}</td><td>{{x.rows|join(', ')}}</td></tr>{% endfor %}</table>{% endif %}
{% if r.unreadable %}<h4>Không đọc được</h4><table><tr><th>Dòng</th><th>Lý do</th></tr>
{% for x in r.unreadable %}<tr class="hold"><td>{{x.row}}</td><td>{{x.reason}}</td></tr>{% endfor %}</table>{% endif %}
{% if r.matched %}<details><summary>{{r.matched|length}} hoá đơn khớp</summary><table><tr><th>Số HĐ</th><th>PO</th><th>Cửa hàng</th><th class="num">Số tiền</th></tr>
{% for x in r.matched %}<tr><td>{{x.invoice_no}}</td><td>{{x.po_no}}</td><td>{{x.store_code}}</td><td class="num">{{money(x.amount)}}</td></tr>{% endfor %}</table></details>{% endif %}
{% endif %}</div>{% endfor %}""", rows=rows)


@app.route("/emails")
def emails():
    rows = q("SELECT * FROM outbound_emails ORDER BY id DESC")
    return render("Email", """<div class="card"><small>Bản học: email được ghi thành file .eml trong data/outbox.</small><table>
<tr><th>Loại</th><th>Tới</th><th>Tiêu đề</th><th>Đính kèm</th><th>Trạng thái</th></tr>{% for e in rows %}<tr><td>{{e.kind}}</td>
<td>{{e.to_address}}</td><td>{{e.subject}}</td><td><small>{{(e.attachment_path or '').split('/')[-1]}}</small></td>
<td><span class="b {{e.status}}">{{e.status}}</span><br><small>{{e.sent_at}}</small></td></tr>{% endfor %}</table></div>""", rows=rows)


@app.route("/audit")
def audit_page():
    rows = q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200")
    return render("Nhật ký", """<div class="card"><table><tr><th>Lúc</th><th>Ai</th><th>Làm gì</th><th>Đối tượng</th><th>Chi tiết</th></tr>
{% for r in rows %}<tr><td><small>{{r.at.strftime('%H:%M:%S')}}</small></td><td>{{r.actor}}</td><td>{{r.action}}</td>
<td>{{r.entity}} {{r.entity_id or ''}}</td><td><small>{{(r.after|string)[:160] if r.after else ''}}</small></td></tr>{% endfor %}</table></div>""",
                  rows=rows)


# ---------------- Chạy bot ----------------
@app.route("/api/version")
def api_version():
    row = q("""SELECT (SELECT coalesce(max(id),0) FROM audit_log) AS a,
                      (SELECT coalesce(max(id),0) FROM zalo_messages) AS z,
                      (SELECT count(*) FROM r1_pages) AS r,
                      (SELECT count(*) FROM phieu) AS p,
                      (SELECT coalesce(max(id),0) FROM match_results) AS m,
                      (SELECT count(*) FROM approvals WHERE status='pending') AS w""")[0]
    return jsonify({"v": f"{row['a']}:{row['z']}:{row['r']}:{row['p']}:{row['m']}:{row['w']}"})


@app.post("/run")
def run_job():
    job = request.form["job"]
    label, args = JOBS[job]
    cmds = [["-m", "bot.scrape_portal"], ["-m", "bot.scrape_amis"]] if job == "scrape" else [args]
    out = []
    for c in cmds:
        r = subprocess.run([sys.executable, *c], capture_output=True, text=True, cwd=ROOT, timeout=600)
        out.append((r.stdout + r.stderr).strip()[-3000:])
    flash(f"▶ {label}\n" + "\n".join(out))
    return redirect(request.referrer or url_for("pending"))


if __name__ == "__main__":
    app.run(
        host=os.environ.get("DASHBOARD_HOST", "127.0.0.1"),
        port=int(os.environ.get("DASHBOARD_PORT", "5050")),
        debug=False,
    )
