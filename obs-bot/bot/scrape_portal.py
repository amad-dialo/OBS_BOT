"""Đọc PO trên portal FreshMart+ -> bảng portal_pos / portal_po_lines.
Mỗi lần chạy: đọc lại toàn bộ dòng của PO và THAY THẾ (PO có thể bị sửa trên portal)."""
import json

from bot.browser import browser_page, login_portal, num
from bot.config import PORTAL_URL
from bot.db import connect


def run() -> int:
    with browser_page() as page, connect() as conn, conn.cursor() as cur:
        login_portal(page)
        po_rows = page.locator("#pos tr:has(td)").all()
        pos = [(r.locator("td.po").inner_text(), r.locator("td.store").inner_text(),
                r.locator("td.date").inner_text(), r.locator("td.status").inner_text()) for r in po_rows]
        for po_no, store, po_date, status in pos:
            page.goto(f"{PORTAL_URL}/po/{po_no}")
            lines = [{"code": r.locator("td.code").inner_text(), "name": r.locator("td.name").inner_text(),
                      "qty": num(r.locator("td.qty").inner_text()), "price": num(r.locator("td.price").inner_text())}
                     for r in page.locator("#lines tr:has(td)").all()]
            cur.execute("""INSERT INTO portal_pos (po_no, store_code, po_date, status, raw, fetched_at)
                           VALUES (%s,%s,%s,%s,%s, now())
                           ON CONFLICT (po_no) DO UPDATE SET store_code=EXCLUDED.store_code, po_date=EXCLUDED.po_date,
                           status=EXCLUDED.status, raw=EXCLUDED.raw, fetched_at=now() RETURNING id""",
                        (po_no, store, po_date, status, json.dumps(lines, ensure_ascii=False)))
            pid = cur.fetchone()["id"]
            cur.execute("DELETE FROM portal_po_lines WHERE po_id=%s", (pid,))
            for l in lines:
                cur.execute("""INSERT INTO portal_po_lines (po_id, item_id, item_code, item_text, qty, unit_price)
                               VALUES (%s, (SELECT id FROM items WHERE fm_code=%s), %s, %s, %s, %s)""",
                            (pid, l["code"], l["code"], l["name"], l["qty"], l["price"]))
    print(f"portal: {len(pos)} PO")
    return len(pos)


if __name__ == "__main__":
    run()
