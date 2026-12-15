"""2 hệ thống GIẢ LẬP chạy trên 1 web server (để Playwright có trang web thật mà điều khiển):

  /amis/     AMIS: đăng nhập, danh sách đơn hàng, sửa số lượng, nút "Xuất hoá đơn"
  /portal/   Portal FreshMart+: đăng nhập, danh sách PO, chi tiết PO
  /mock/new  Form tạo đơn test bằng tay (PO + đơn AMIS + ảnh phiếu thả vào inbox)

Không có Zalo: ảnh phiếu nằm trong thư mục mock/data/inbox/ (xem mock/generate.py).

Chạy:  python mock/app.py      (mặc định http://127.0.0.1:5001)
Tài khoản giả: demo / demo. Dữ liệu nằm ở mock/data/mock.db (tạo bằng mock/generate.py).

LƯU Ý CHỦ Ý: AMIS giả CHO PHÉP bấm "Xuất hoá đơn" nhiều lần (tạo hoá đơn trùng), giống rủi ro ngoài đời.
Chống trùng là việc của bot, không trông vào hệ thống bên ngoài.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from functools import wraps
from pathlib import Path

import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flask import Flask, abort, g, redirect, render_template_string, request, send_from_directory, url_for

DATA = Path(os.environ.get("MOCK_DATA", Path(__file__).resolve().parent / "data"))
app = Flask(__name__)
app.secret_key = "mock-only"

BASE = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>{{title}}</title>
<style>body{font-family:system-ui,sans-serif;margin:24px;color:#222}table{border-collapse:collapse}
td,th{border:1px solid #ccc;padding:6px 10px}th{background:#eef}.bar{padding:8px 12px;color:#fff;margin:-24px -24px 16px}
input[type=number]{width:90px}</style></head><body>
<div class="bar" style="background:{{color}}">{{system}}</div>{{body|safe}}</body></html>"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DATA / "mock.db")
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def _close(_):
    if "db" in g:
        g.db.close()


def page(system, color, title, body):
    return render_template_string(BASE, system=system, color=color, title=title, body=body)


def need_login(cookie, login_endpoint):
    def deco(fn):
        @wraps(fn)
        def inner(*a, **kw):
            if request.cookies.get(cookie) != "ok":
                return redirect(url_for(login_endpoint))
            return fn(*a, **kw)
        return inner
    return deco


def login_form(system, color, action, error=""):
    return page(system, color, "Đăng nhập", f"""<h2>Đăng nhập {system}</h2><p style="color:red">{error}</p>
      <form method="post" action="{action}"><input name="user" placeholder="Tài khoản">
      <input name="password" type="password" placeholder="Mật khẩu"><button id="login">Đăng nhập</button></form>""")


def do_login(cookie, system, color, home):
    if request.method == "POST":
        if request.form.get("user") == "demo" and request.form.get("password") == "demo":
            r = redirect(url_for(home))
            r.set_cookie(cookie, "ok")
            return r
        return login_form(system, color, request.path, "Sai tài khoản")
    return login_form(system, color, request.path)


# ======================= PORTAL FRESHMART+ =======================
PORTAL = ("Portal nhà cung cấp FreshMart+ (giả lập)", "#d33")


@app.route("/portal/login", methods=["GET", "POST"])
def portal_login():
    return do_login("portal", *PORTAL, "portal_pos")


@app.route("/portal/pos")
@need_login("portal", "portal_login")
def portal_pos():
    rows = db().execute("SELECT * FROM portal_pos ORDER BY po_no").fetchall()
    trs = "".join(f'<tr><td class="po"><a href="/portal/po/{r["po_no"]}">{r["po_no"]}</a></td>'
                  f'<td class="store">{r["store_code"]}</td><td class="date">{r["po_date"]}</td>'
                  f'<td class="status">{r["status"]}</td></tr>' for r in rows)
    return page(*PORTAL, "PO", f"""<h2>Đơn đặt hàng (PO)</h2><table id="pos"><tr><th>Số PO</th><th>Cửa hàng</th>
      <th>Ngày PO</th><th>Trạng thái</th></tr>{trs}</table>""")


@app.route("/portal/po/<po_no>")
@need_login("portal", "portal_login")
def portal_po(po_no):
    po = db().execute("SELECT * FROM portal_pos WHERE po_no=?", (po_no,)).fetchone() or abort(404)
    lines = db().execute("SELECT * FROM portal_lines WHERE po_no=?", (po_no,)).fetchall()
    trs = "".join(f'<tr><td class="code">{l["fm_code"]}</td><td class="name">{l["name"]}</td>'
                  f'<td class="qty">{l["qty"]:,.0f}</td><td class="price">{l["price"]:,.0f}</td></tr>' for l in lines)
    return page(*PORTAL, po_no, f"""<h2>PO <span id="po-no">{po_no}</span></h2>
      <p>Cửa hàng: <span id="store">{po["store_code"]}</span> · Ngày: <span id="po-date">{po["po_date"]}</span></p>
      <table id="lines"><tr><th>Mã hàng</th><th>Tên hàng</th><th>Số lượng</th><th>Đơn giá</th></tr>{trs}</table>""")


# ======================= AMIS =======================
AMIS = ("MISA AMIS Kế toán (giả lập)", "#1a7f37")


@app.route("/amis/login", methods=["GET", "POST"])
def amis_login():
    return do_login("amis", *AMIS, "amis_orders")


@app.route("/amis/orders")
@need_login("amis", "amis_login")
def amis_orders():
    rows = db().execute("""SELECT o.*, group_concat(i.invoice_no) AS invoices FROM amis_orders o
                           LEFT JOIN amis_invoices i ON i.order_no=o.order_no GROUP BY o.order_no""").fetchall()
    trs = "".join(f'<tr><td class="order-no"><a href="/amis/order/{r["order_no"]}">{r["order_no"]}</a></td>'
                  f'<td class="customer">{r["customer"]}</td><td class="store">{r["store_code"]}</td>'
                  f'<td class="po">{r["po_no"]}</td><td class="date">{r["order_date"]}</td>'
                  f'<td class="status">{r["status"]}</td><td class="invoice">{r["invoices"] or ""}</td></tr>'
                  for r in rows)
    return page(*AMIS, "Đơn hàng", f"""<h2>Đơn đặt hàng bán</h2><table id="orders"><tr><th>Số đơn</th>
      <th>Khách hàng</th><th>Cửa hàng</th><th>Số PO</th><th>Ngày</th><th>Trạng thái</th><th>Hoá đơn</th></tr>{trs}</table>""")


@app.route("/amis/order/<order_no>", methods=["GET", "POST"])
@need_login("amis", "amis_login")
def amis_order(order_no):
    con = db()
    o = con.execute("SELECT * FROM amis_orders WHERE order_no=?", (order_no,)).fetchone() or abort(404)
    if request.method == "POST":  # Lưu số lượng đã sửa
        for k, v in request.form.items():
            if k.startswith("qty_"):
                con.execute("UPDATE amis_lines SET qty=? WHERE order_no=? AND sku=?", (float(v), order_no, k[4:]))
        con.commit()
        return redirect(request.path + "?saved=1")
    lines = con.execute("SELECT * FROM amis_lines WHERE order_no=?", (order_no,)).fetchall()
    invs = con.execute("SELECT * FROM amis_invoices WHERE order_no=?", (order_no,)).fetchall()
    trs = "".join(f'<tr data-sku="{l["sku"]}"><td class="sku">{l["sku"]}</td><td class="name">{l["name"]}</td>'
                  f'<td><input type="number" step="any" class="qty" name="qty_{l["sku"]}" value="{l["qty"]:g}"></td>'
                  f'<td class="price">{l["price"]:,.0f}</td></tr>' for l in lines)
    inv_html = "".join(f'<li class="invoice-no">{i["invoice_no"]} · {i["total"]:,.0f}đ · {i["issued_at"]}</li>'
                       for i in invs) or "<li>(chưa có)</li>"
    saved = '<p id="saved" style="color:green">Đã lưu.</p>' if request.args.get("saved") else ""
    return page(*AMIS, order_no, f"""<h2>Đơn <span id="order-no">{order_no}</span></h2>{saved}
      <p>Khách: {o["customer"]} · Email nhận HĐ: <span id="customer-email">{o["customer_email"]}</span>
      · Cửa hàng: <span id="store">{o["store_code"]}</span> · PO: <span id="po">{o["po_no"]}</span>
      · Ngày: <span id="order-date">{o["order_date"]}</span></p>
      <form id="edit" method="post"><table id="lines"><tr><th>Mã hàng</th><th>Tên</th><th>Số lượng</th>
      <th>Đơn giá</th></tr>{trs}</table><button id="save">Lưu</button></form>
      <h3>Hoá đơn</h3><ul id="invoices">{inv_html}</ul>
      <form method="post" action="/amis/order/{order_no}/issue"><button id="issue-invoice">Xuất hoá đơn</button></form>""")


@app.post("/amis/order/<order_no>/issue")
@need_login("amis", "amis_login")
def amis_issue(order_no):
    con = db()
    total = con.execute("SELECT sum(qty*price) FROM amis_lines WHERE order_no=?", (order_no,)).fetchone()[0]
    n = con.execute("SELECT count(*) FROM amis_invoices").fetchone()[0] + 1
    inv = f"HD{datetime.now():%y%m}{n:05d}"
    con.execute("INSERT INTO amis_invoices VALUES (?,?,?,?)", (inv, order_no, total, datetime.now().isoformat(" ", "seconds")))
    con.execute("UPDATE amis_orders SET status='Đã xuất HĐ' WHERE order_no=?", (order_no,))
    con.commit()
    return redirect(f"/amis/order/{order_no}")


# ======================= TẠO ĐƠN TEST BẰNG TAY =======================
# 1 form = 1 tình huống: PO trên portal + đơn AMIS + (tuỳ chọn) ảnh phiếu thả vào inbox.
# Cố ý cho nhập lệch (số lượng, đơn giá, thiếu dấu, ảnh mờ, caption tách rời) để xem bot phản ứng.
from datetime import timedelta  # noqa: E402

import generate as G  # noqa: E402  (mock/generate.py: vẽ ảnh phiếu + "đáp án")

NEW_FORM = """<h2>Tạo đơn test</h2>
<p>Điền số lượng / đơn giá cho từng nguồn. Để 0 ở cột nào = mặt hàng đó không có ở nguồn đó.
Xong thì sang dashboard bấm <b>▶ R1 · đọc ảnh phiếu</b>, <b>▶ Đọc AMIS + portal</b>, <b>▶ R2</b>.</p>
<form method="post">
<p>Cửa hàng <select name="store">{stores}</select> &nbsp; Số PO <input name="po_no" value="{po}" size="12">
&nbsp; Tài xế <select name="sender"><option value="u1">Tài xế Hùng</option><option value="u2">Tài xế Nam</option></select></p>
<table><tr><th>Mã hàng</th><th>Tên</th><th>SL trên PO</th><th>Giá PO</th><th>SL trên AMIS</th><th>Giá AMIS</th><th>SL thực nhận (phiếu)</th></tr>
{rows}</table>
<p><b>Dấu trên phiếu</b>: <label><input type="radio" name="seal" value="full" checked> Có dấu + chữ ký</label>
<label><input type="radio" name="seal" value="nosign"> Có dấu, thiếu chữ ký</label>
<label><input type="radio" name="seal" value="none"> Không có dấu</label></p>
<p><b>Gửi ảnh phiếu</b>: <label><input type="radio" name="send" value="inline" checked> Ảnh kèm caption</label>
<label><input type="radio" name="send" value="separate"> Caption gửi riêng 30 giây sau</label>
<label><input type="radio" name="send" value="nocaption"> Không caption</label>
<label><input type="radio" name="send" value="wrongcap"> Caption sai cửa hàng</label>
<label><input type="radio" name="send" value="no"> Chưa gửi (chỉ tạo PO + đơn AMIS)</label></p>
<p><b>Gửi vào đâu</b>:
<label><input type="radio" name="target" value="manual" checked> Tự tải ảnh về gửi tay lên Zalo thật (chỉ tạo PO + AMIS, không tự thả inbox)</label><br>
<label><input type="radio" name="target" value="zalo"> Zalo Web thật, nhóm test <input name="group" value="OBS Test" size="14"> (bot tự gửi bằng Playwright)</label><br>
<label><input type="radio" name="target" value="inbox"> Thư mục inbox (nhanh, không cần Zalo)</label>
<br><small>Zalo: bot (Playwright) hoặc bạn tự gửi ảnh vào nhóm test bằng tài khoản Zalo đang đăng nhập. Poller R1 (scripts/run_zalo_live.py) sẽ đọc lại từ nhóm đó mỗi 30 giây.</small></p>
<p><label><input type="checkbox" name="blurry"> Ảnh bị mờ (bot phải dừng lại hỏi)</label>
&nbsp; <label>Chia phiếu thành <input type="number" name="pages" value="1" min="1" max="3" style="width:50px"> trang (dấu ở trang cuối)</label></p>
<button id="create">Tạo</button></form>
<h3>Đơn test đã tạo</h3><ul>{done}</ul>"""


@app.route("/mock/new", methods=["GET", "POST"])
def mock_new():
    con = db()
    if request.method == "GET":
        n = con.execute("SELECT count(*) FROM portal_pos").fetchone()[0]
        stores = "".join(f'<option value="{c}">{v[0]}</option>' for c, v in G.STORES.items())
        rows = "".join(
            f'<tr><td>{c}</td><td>{v[1]}</td><td><input type="number" step="any" name="po_qty_{c}" value="0"></td>'
            f'<td><input type="number" name="po_price_{c}" value="{v[3]}"></td>'
            f'<td><input type="number" step="any" name="amis_qty_{c}" value="0"></td>'
            f'<td><input type="number" name="amis_price_{c}" value="{v[3]}"></td>'
            f'<td><input type="number" step="any" name="phieu_qty_{c}" value="0"></td></tr>' for c, v in G.ITEMS.items())
        done = "".join(f'<li>PO {r["po_no"]} · cửa hàng {r["store_code"]}</li>' for r in
                       con.execute("SELECT * FROM portal_pos WHERE status='Test tay' ORDER BY po_no DESC").fetchall())
        return page("Tạo đơn test (giả lập)", "#7c3aed", "Tạo đơn test",
                    NEW_FORM.format(stores=stores, po=f"42040091{n + 1:02d}", rows=rows, done=done or "<li>(chưa có)</li>"))

    f = request.form
    store, po = f["store"], f["po_no"].strip()
    if con.execute("SELECT 1 FROM portal_pos WHERE po_no=?", (po,)).fetchone():
        return page("Tạo đơn test (giả lập)", "#7c3aed", "Lỗi", f"<p>PO {po} đã có. <a href='/mock/new'>Quay lại</a></p>")
    val = lambda k: float(f.get(k) or 0)  # noqa: E731
    codes = [c for c in G.ITEMS if val(f"po_qty_{c}") or val(f"amis_qty_{c}") or val(f"phieu_qty_{c}")]
    if not codes:
        return page("Tạo đơn test (giả lập)", "#7c3aed", "Lỗi", "<p>Chưa nhập mặt hàng nào. <a href='/mock/new'>Quay lại</a></p>")
    n_order = con.execute("SELECT count(*) FROM amis_orders").fetchone()[0] + 1
    order_no = f"DH{n_order:05d}"
    con.execute("INSERT INTO portal_pos VALUES (?,?,?,?)", (po, store, G.PO_DATE, "Test tay"))
    con.execute("INSERT INTO amis_orders (order_no, customer, customer_email, store_code, po_no, order_date) VALUES (?,?,?,?,?,?)",
                (order_no, G.CLIENT[1], G.CLIENT[2], store, po, G.PO_DATE))
    for c in codes:
        sku, name = G.ITEMS[c][0], G.ITEMS[c][1]
        if val(f"po_qty_{c}"):
            con.execute("INSERT INTO portal_lines VALUES (?,?,?,?,?)", (po, c, name, val(f"po_qty_{c}"), val(f"po_price_{c}")))
        if val(f"amis_qty_{c}"):
            con.execute("INSERT INTO amis_lines VALUES (?,?,?,?,?)", (order_no, sku, name, val(f"amis_qty_{c}"), val(f"amis_price_{c}")))

    info = [f"PO <b>{po}</b> trên portal, đơn AMIS <b>{order_no}</b>."]
    recv = {c: val(f"phieu_qty_{c}") for c in codes if val(f"phieu_qty_{c}")}
    target = f.get("target") or "inbox"
    to_zalo = target == "zalo"
    to_manual = target == "manual"
    files = []
    if f["send"] != "no" and recv:
        out_dir = G.DATA / "outgoing" if (to_zalo or to_manual) else G.INBOX
        out_dir.mkdir(parents=True, exist_ok=True)
        mid = G.next_msg_id("t")
        if to_zalo or to_manual:  # số phiếu không được trùng với các lần tạo/gửi Zalo trước
            mid = f"t{len(list(out_dir.glob('*_p1.png'))) + 500:03d}"
        so_phieu = f"52099{int(mid[1:]):05d}"
        seal = {"full": {"signature": True}, "nosign": {"signature": False}, "none": None}[f["seal"]]
        blurry = bool(f.get("blurry"))
        n_pages = max(1, min(3, int(f.get("pages") or 1), len(recv)))
        rc = list(recv)
        chunks = [rc[i::n_pages] for i in range(n_pages)]
        for p_i, part in enumerate(chunks, start=1):
            fname = f"T{po}_p{p_i}.png"
            G.render_phieu(so_phieu, po, store, part, recv, p_i, n_pages, seal if p_i == n_pages else None, blurry) \
                .save(out_dir / fname)
            if not (to_zalo or to_manual):
                (G.DATA / "truth" / f"{fname}.json").write_text(json.dumps(
                    G.truth_for(so_phieu, po, store, part, recv, p_i, n_pages, seal, blurry), ensure_ascii=False), encoding="utf-8")
            files.append(fname)
        if not (to_zalo or to_manual):
            G.write_truth_index()
        caption = {"inline": f"{store}-10/12", "wrongcap": "8499-10/12"}.get(f["send"])
        now = datetime.now().replace(microsecond=0)
        if to_zalo:
            con.commit()  # PO + đơn AMIS lưu trước, dù gửi Zalo có lỗi
            group = (f.get("group") or "OBS Test").strip()
            cap = {"inline": f"{store}-10/12", "separate": f"{store}-10/12", "wrongcap": "8499-10/12"}.get(f["send"])
            cmd = [sys.executable, "-m", "bot.zalo_send", "--group", group, "--wait-login", "0",
                   *(["--caption", cap] if cap else []), *[str(out_dir / x) for x in files]]
            env = {**os.environ, "ZALO_HEADLESS": os.environ.get("ZALO_HEADLESS", "1"), "PYTHONIOENCODING": "utf-8"}
            try:
                r = subprocess.run(cmd, cwd=str(Path(__file__).resolve().parent.parent), env=env, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=300)
                log, ok = (r.stdout + r.stderr).strip(), r.returncode == 0
            except subprocess.TimeoutExpired:
                log, ok = "Quá 5 phút (chưa quét QR?)", False
            info.append(f"{'✓ Đã gửi' if ok else '✗ LỖI gửi'} {len(files)} ảnh phiếu <b>{so_phieu}</b> vào Zalo nhóm "
                        f"<b>{group}</b>.<pre style='background:#f6f6f6;padding:8px'>{log[-2000:]}</pre>")
        elif to_manual:
            info.append(
                f"Đã tạo {len(files)} ảnh phiếu <b>{so_phieu}</b> (chưa thả vào inbox). "
                f"Bấm nút tải ảnh bên dưới rồi gửi vào nhóm Zalo <b>OBS Test</b> — bot sẽ tự quét trong ≤30s!"
            )
        else:
            G.write_inbox_msg(mid, f["sender"], now, caption, files)
            if f["send"] == "separate":
                G.write_inbox_msg(G.next_msg_id("t"), f["sender"], now + timedelta(seconds=30), f"{store}-10/12", [])
            info.append(f"Đã thả {len(files)} ảnh phiếu <b>{so_phieu}</b> vào inbox "
                        f"({'mờ, ' if blurry else ''}dấu: {f['seal']}, caption: {f['send']}).")
    con.commit()
    imgs = "".join(
        f'<div style="display:inline-block;margin:6px;vertical-align:top">'
        f'<img src="/mock/img/{x}" width="420" style="display:block;border:1px solid #ccc">'
        + (f'<a href="/mock/img/{x}?dl=1" style="display:inline-block;margin-top:4px;font-weight:600">⬇ Tải ảnh {x} để gửi Zalo</a>'
           if (to_manual or to_zalo) else "")
        + "</div>"
        for x in files
    )
    return page("Tạo đơn test (giả lập)", "#7c3aed", "Đã tạo", f"""<h2>Đã tạo</h2><p>{'<br>'.join(info)}</p><div>{imgs}</div>
      <p>Tiếp theo: {"poller Zalo (scripts/run_zalo_live.py --sync-dashboard) tự kéo ảnh về inbox rồi chạy R1 + R2 (≤30s); xem" if (to_zalo or to_manual) else "mở"} <a href="http://127.0.0.1:5050">dashboard</a>{"" if (to_zalo or to_manual) else " → bấm ▶ R1 · đọc ảnh phiếu → ▶ Đọc AMIS + portal → ▶ R2"}.</p>
      <p><a href="/mock/new">＋ Tạo đơn khác</a></p>""")


@app.route("/mock/img/<path:name>")
def mock_img(name):
    d = G.INBOX if (G.INBOX / name).exists() else G.DATA / "outgoing"
    return send_from_directory(d, name, as_attachment=bool(request.args.get("dl")))


@app.route("/mock/bang-ke", methods=["GET", "POST"])
def mock_bang_ke():
    """Giả lập kế toán FreshMart+ gửi email bảng kê (gọi mock/make_bang_ke.py)."""
    msg = ""
    if request.method == "POST":
        cmd = [sys.executable, str(Path(__file__).resolve().parent / "make_bang_ke.py")]
        if request.form.get("kind") == "clean":
            cmd.append("--clean")
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        msg = f"<pre style='background:#f6f6f6;padding:8px'>{(r.stdout + r.stderr).strip()}</pre>"
    n = db().execute("SELECT count(*) FROM amis_invoices").fetchone()[0]
    return page("Bảng kê FreshMart+ (giả lập)", "#d33", "Bảng kê", f"""<h2>Gửi email bảng kê thanh toán</h2>
      <p>AMIS giả đang có <b>{n}</b> hoá đơn. Bảng kê lấy các hoá đơn này (cần duyệt + chạy Executor trước để có hoá đơn).</p>
      <form method="post"><button name="kind" value="errors" id="bk-errors">Gửi bảng kê CÓ LỖI (thiếu / thừa / lệch / trùng)</button>
      <button name="kind" value="clean" id="bk-clean">Gửi bảng kê ĐÚNG HẾT</button></form>{msg}
      <p>Tiếp theo: trên <a href="http://127.0.0.1:5050/bang-ke">dashboard</a> bấm <b>▶ R3 · bảng kê</b>.</p>""")


@app.route("/")
def index():
    return page("Hệ thống giả lập", "#555", "Mock", """<ul>
      <li><a href="/amis/orders">AMIS</a></li><li><a href="/portal/pos">Portal FreshMart+</a></li>
      <li><a href="/mock/new"><b>＋ Tạo đơn test bằng tay</b></a></li>
      <li><a href="/mock/bang-ke">Gửi email bảng kê FreshMart+ (cho R3)</a></li></ul>""")


if __name__ == "__main__":
    app.run(
        host=os.environ.get("MOCK_HOST", "127.0.0.1"),
        port=int(os.environ.get("MOCK_PORT", "5001")),
        debug=False,
    )
