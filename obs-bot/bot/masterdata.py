"""Nạp danh mục vào Postgres: khách hàng, cửa hàng (+ email người phụ trách từ file Excel trên Drive), hàng hoá.
Ngoài đời: tải file Excel từ Google Drive (API Drive hoặc export CSV). Ở đây: masterdata/*.csv.
Chạy lại thoải mái: dùng UPSERT (ON CONFLICT ... DO UPDATE)."""
import csv

from bot.config import ROOT
from bot.db import connect


def load():
    m = ROOT / "masterdata"
    with connect() as conn, conn.cursor() as cur:
        for r in csv.DictReader(open(m / "clients.csv", encoding="utf-8")):
            cur.execute("""INSERT INTO clients (code, name, invoice_email, term_days, due_basis) VALUES (%s,%s,%s,%s,%s)
                           ON CONFLICT (code) DO UPDATE SET name=EXCLUDED.name, invoice_email=EXCLUDED.invoice_email,
                           term_days=EXCLUDED.term_days, due_basis=EXCLUDED.due_basis""",
                        (r["code"], r["name"], r["invoice_email"], int(r["term_days"]), r["due_basis"]))
        for r in csv.DictReader(open(m / "stores_drive.csv", encoding="utf-8")):
            cur.execute("""INSERT INTO stores (store_code, client_id, name, responsible_email)
                           VALUES (%s, (SELECT id FROM clients WHERE code=%s), %s, %s)
                           ON CONFLICT (store_code) DO UPDATE SET name=EXCLUDED.name,
                           responsible_email=EXCLUDED.responsible_email, updated_at=now()""",
                        (r["store_code"], r["client_code"], r["name"], r["responsible_email"]))
        for r in csv.DictReader(open(m / "items.csv", encoding="utf-8")):
            cur.execute("""INSERT INTO items (sku, fm_code, name, unit) VALUES (%s,%s,%s,%s)
                           ON CONFLICT (sku) DO UPDATE SET fm_code=EXCLUDED.fm_code, name=EXCLUDED.name""",
                        (r["amis_sku"], r["fm_code"], r["name"], r["unit"]))
    print("masterdata: OK")


if __name__ == "__main__":
    load()
