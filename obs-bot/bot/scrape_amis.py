"""Đọc đơn hàng AMIS -> bảng amis_orders / amis_order_lines (map mã AMIS -> items qua sku).
read_order() được executor dùng lại để KIỂM TRA sau khi sửa / xuất hoá đơn."""
import json

from bot.browser import browser_page, login_amis, num
from bot.config import AMIS_URL
from bot.db import connect


def read_order(page, order_no: str) -> dict:
    page.goto(f"{AMIS_URL}/order/{order_no}")
    lines = []
    for r in page.locator("#lines tr[data-sku]").all():
        lines.append({"sku": r.get_attribute("data-sku"), "name": r.locator("td.name").inner_text(),
                      "qty": float(r.locator("input.qty").input_value()), "price": num(r.locator("td.price").inner_text())})
    return {"order_no": order_no, "po_no": page.inner_text("#po"), "store": page.inner_text("#store"),
            "order_date": page.inner_text("#order-date"), "customer_email": page.inner_text("#customer-email"),
            "lines": lines,
            "invoices": [t.split(" · ")[0] for t in page.locator("#invoices li.invoice-no").all_inner_texts()]}


def save_order(cur, o: dict) -> None:
    cur.execute("""INSERT INTO amis_orders (amis_order_no, client_id, store_code, po_no, order_date, total_amount, raw, fetched_at)
                   VALUES (%s, (SELECT client_id FROM stores WHERE store_code=%s), %s, %s, %s, %s, %s, now())
                   ON CONFLICT (amis_order_no) DO UPDATE SET store_code=EXCLUDED.store_code, po_no=EXCLUDED.po_no,
                   order_date=EXCLUDED.order_date, total_amount=EXCLUDED.total_amount, raw=EXCLUDED.raw, fetched_at=now()
                   RETURNING id""",
                (o["order_no"], o["store"], o["store"], o["po_no"], o["order_date"],
                 sum(l["qty"] * l["price"] for l in o["lines"]), json.dumps(o, ensure_ascii=False)))
    oid = cur.fetchone()["id"]
    cur.execute("DELETE FROM amis_order_lines WHERE order_id=%s", (oid,))
    for l in o["lines"]:
        cur.execute("""INSERT INTO amis_order_lines (order_id, item_id, item_sku, item_text, qty, unit_price, amount)
                       VALUES (%s, (SELECT id FROM items WHERE sku=%s), %s, %s, %s, %s, %s)""",
                    (oid, l["sku"], l["sku"], l["name"], l["qty"], l["price"], l["qty"] * l["price"]))


def run() -> int:
    with browser_page() as page, connect() as conn, conn.cursor() as cur:
        login_amis(page)
        order_nos = page.locator("#orders td.order-no").all_inner_texts()
        for no in order_nos:
            save_order(cur, read_order(page, no))
    print(f"amis: {len(order_nos)} đơn")
    return len(order_nos)


if __name__ == "__main__":
    run()
