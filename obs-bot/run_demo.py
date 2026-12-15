"""CHẠY CẢ LUỒNG trên hệ thống giả lập bằng 1 lệnh:   python run_demo.py
   python run_demo.py --ui   -> chạy tới bước duyệt rồi mở dashboard để Minh tự duyệt trên web
Cần: Postgres (DATABASE_URL), repo R1 OBS_BOT (R1_SRC), `pip install -r requirements.txt`, `playwright install chromium`.
CẢNH BÁO: xoá sạch và tạo lại database trong DATABASE_URL -> dùng database riêng cho demo."""
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

def _find_root() -> Path:
    """Tìm thư mục obs-bot: cạnh file này -> thư mục hiện tại -> biến OBS_BOT_HOME.
    (VS Code Code Runner khi BÔI ĐEN code sẽ chạy 1 bản copy tạm ở thư mục khác -> lỗi 'No module named bot'.)"""
    for c in (Path(__file__).resolve().parent, Path.cwd(), Path(os.environ.get("OBS_BOT_HOME", "."))):
        if (c / "bot" / "__init__.py").exists():
            return c.resolve()
    sys.exit("Không tìm thấy thư mục obs-bot. Mở Terminal: cd đường/dẫn/obs-bot && python run_demo.py "
             "(trong VS Code: đừng bôi đen code khi bấm Run, hoặc đặt biến OBS_BOT_HOME).")


ROOT = _find_root()
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BOT_DATA", str(ROOT / "data"))


def step(title):
    print(f"\n{'=' * 70}\n{title}\n{'=' * 70}")


def sh(*args):
    subprocess.run([sys.executable, *args], check=True)


def main():
    from bot.db import connect
    step("0. Reset: tạo lại schema Postgres + sinh dữ liệu giả (DB AMIS/portal + ảnh phiếu vào inbox) + xoá dữ liệu bot cũ")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        cur.execute((ROOT / "db/schema.sql").read_text(encoding="utf-8"))
    shutil.rmtree(os.environ["BOT_DATA"], ignore_errors=True)
    sh("mock/generate.py")
    sh("-m", "bot.masterdata")

    step("1. Bật web giả lập (AMIS / portal FreshMart+) ở http://127.0.0.1:5001")
    srv = subprocess.Popen([sys.executable, "mock/app.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen("http://127.0.0.1:5001/"); break
            except Exception:
                time.sleep(0.2)

        step("2-3. R1: đọc thư mục inbox (ảnh phiếu + .json mỗi tin) -> gom album/caption -> đọc phiếu -> gom trang")
        sh("-m", "bot.r1_pipeline")

        step("4. Đọc PO trên portal + đơn hàng AMIS (Playwright) -> Postgres")
        sh("-m", "bot.scrape_portal")
        sh("-m", "bot.scrape_amis")

        step("5. R2 three-way match")
        sh("r2/run_r2.py")
        step("6. Việc chờ duyệt")
        sh("-m", "bot.approve", "list")

        if "--ui" in sys.argv:
            step("Mở dashboard: http://127.0.0.1:5050  (Ctrl+C để dừng). Duyệt trên web, rồi bấm ▶ Executor, ▶ R2...")
            subprocess.run([sys.executable, "dashboard/app.py"])
            return

        step("7. Minh duyệt hết (trừ HOLD) + quyết HOLD PO 4204009008: 'Sửa AMIS theo phiếu'")
        sh("-m", "bot.approve", "ok-all")
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM approvals WHERE kind='hold_decision' AND payload->>'po_no'='4204009008'")
            hold_id = cur.fetchone()["id"]
        sh("-m", "bot.approve", "fix", str(hold_id))

        step("8. Executor: sửa AMIS -> xuất hoá đơn -> email (hộp thư giả data/outbox)")
        sh("-m", "bot.executor")
        step("9. R2 chạy lại: PO 4204009008 giờ MATCH -> duyệt -> executor")
        sh("r2/run_r2.py")
        sh("-m", "bot.approve", "ok-all")
        sh("-m", "bot.executor")

        step("10. Chạy lại toàn bộ lần nữa: KHÔNG được có hoá đơn / email trùng")
        sh("-m", "bot.r1_pipeline")
        sh("r2/run_r2.py")
        sh("-m", "bot.executor")

        step("11. R3: FreshMart+ gửi email bảng kê (cài lỗi thiếu / thừa / lệch / trùng) -> R3 so với hoá đơn -> báo cáo")
        sh("mock/make_bang_ke.py")
        sh("r3/run_r3.py")
        step("12. R3 chạy lại: email đã xử lý -> bỏ qua, không gửi báo cáo trùng")
        sh("r3/run_r3.py")
    finally:
        srv.terminate()

    step("KẾT QUẢ")
    import sqlite3
    inv = sqlite3.connect(ROOT / "mock/data/mock.db").execute(
        "SELECT order_no, count(*) FROM amis_invoices GROUP BY 1").fetchall()
    print("Hoá đơn trong AMIS giả:", inv, "-> trùng:", [o for o, n in inv if n > 1] or "không")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT ON (po_no) po_no, outcome, diffs->'reasons' AS reasons
                       FROM match_results ORDER BY po_no, run_at DESC""")
        for r in cur.fetchall():
            print(f"  {r['po_no']}  {r['outcome']:12} {r['reasons']}")
        cur.execute("SELECT kind, status, count(*) n FROM approvals GROUP BY 1,2 ORDER BY 1,2")
        print("Approvals:", [(r["kind"], r["status"], r["n"]) for r in cur.fetchall()])
        cur.execute("SELECT id, report->'counts' AS c, report->>'ok' AS ok FROM bang_ke ORDER BY id")
        for b in cur.fetchall():
            print(f"Bảng kê #{b['id']}: ok={b['ok']} {b['c']}")
    print("Email (file .eml):", len(list(Path(os.environ["BOT_DATA"], "outbox").glob("*.eml"))),
          "->", Path(os.environ["BOT_DATA"], "outbox"))


if __name__ == "__main__":
    main()
