"""Đăng nhập Zalo Web 1 lần (dùng CÙNG profile trình duyệt với poller, nên poller dùng lại phiên).
Ngoài đời: chạy với HEADLESS=0, cửa sổ Chrome hiện mã QR, kế toán quét bằng app Zalo trên điện thoại.
Bản giả lập: tự bấm nút "Giả lập quét QR"."""
from playwright.sync_api import sync_playwright

from bot import config


def login(simulate: bool = True) -> None:
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(config.DATA_DIR / "zalo_profile"), headless=config.HEADLESS)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(config.ZALO_URL)
        if simulate and page.locator("#simulate-scan").count():
            page.click("#simulate-scan")
        else:
            input("Quét mã QR trên cửa sổ Chrome rồi bấm Enter...")
        ctx.close()
    print("Zalo: đã đăng nhập")


if __name__ == "__main__":
    login()
