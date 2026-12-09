"""3 hệ thống GIẢ LẬP chạy trên 1 web server (để Playwright có trang web thật mà điều khiển):

  /zalo/     Zalo Web: đăng nhập QR giả, ô tìm kiếm, nhóm "OBS Giao Hàng", tin nhắn ảnh + caption
  /amis/     AMIS: đăng nhập, danh sách đơn hàng, sửa số lượng, nút "Xuất hoá đơn"
  /portal/   Portal FreshMart+: đăng nhập, danh sách PO, chi tiết PO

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

from flask import Flask, abort, g, redirect, render_template_string, request, send_from_directory, url_for

DATA = Path(os.environ.get("MOCK_DATA", Path(__file__).resolve().parent / "data"))
app = Flask(__name__)
app.secret_key = "mock-only"
ZALO_SESSION_HOURS = float(os.environ.get("ZALO_SESSION_HOURS", "8"))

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


# ======================= ZALO =======================
# DOM cố ý khớp selector trong ZaloWebPoller của repo R1 (div.qrcode, input#contact-search-input, div[data-id])

@app.route("/zalo/")
def zalo_home():
    ts = request.cookies.get("zalo_login_at")
    if not ts or (datetime.now() - datetime.fromisoformat(ts)).total_seconds() > ZALO_SESSION_HOURS * 3600:
        return page("Zalo Web (giả lập)", "#0068ff", "Zalo", """
          <h2>Đăng nhập với mã QR</h2><div class="qrcode" style="width:180px;height:180px;background:
          repeating-linear-gradient(45deg,#000 0 8px,#fff 8px 16px)"></div>
          <p>Ngoài đời: mở app Zalo trên điện thoại để quét. Ở đây: bấm nút dưới (giả lập người quét).</p>
          <form method="post" action="/zalo/scan"><button id="simulate-scan">Giả lập quét QR</button></form>""")
    rows = db().execute("SELECT * FROM zalo_msgs ORDER BY ts").fetchall()
    msgs = []
    for m in rows:
        imgs = "".join(f'<img src="/zalo/img/{f}" width="360" style="display:block;margin:4px 0">'
                       for f in json.loads(m["images"]))
        text = f'<div class="text">{m["text"]}</div>' if m["text"] else ""
        msgs.append(f'<div class="row"><small class="meta">{m["sender_name"]} · {m["ts"][11:16]}</small>'
                    f'<div class="chat-item" data-id="{m["id"]}" data-sender-id="{m["sender_id"]}" '
                    f'data-time="{m["ts"]}+07:00">{imgs}{text}</div></div><hr>')
    return page("Zalo Web (giả lập)", "#0068ff", "Zalo", f"""
      <input id="contact-search-input" placeholder="Tìm kiếm" oninput="document.getElementById('c').style.display='block'">
      <div id="c" style="display:none"><p class="contact" style="cursor:pointer"
        onclick="document.getElementById('chat').style.display='block'">OBS Giao Hàng</p></div>
      <div id="chat" style="display:none"><h3>Nhóm: OBS Giao Hàng</h3>{''.join(msgs)}</div>""")


@app.post("/zalo/scan")
def zalo_scan():
    r = redirect("/zalo/")
    r.set_cookie("zalo_login_at", datetime.now().isoformat(), max_age=30 * 86400)
    return r


@app.route("/zalo/img/<path:name>")
def zalo_img(name):
    return send_from_directory(DATA / "zalo_img", name)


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


@app.route("/")
def index():
    return page("Hệ thống giả lập", "#555", "Mock", """<ul><li><a href="/zalo/">Zalo Web</a></li>
      <li><a href="/amis/orders">AMIS</a></li><li><a href="/portal/pos">Portal FreshMart+</a></li></ul>""")


if __name__ == "__main__":
    app.run(port=int(os.environ.get("MOCK_PORT", "5001")), debug=False)
