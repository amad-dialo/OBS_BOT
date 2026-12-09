"""Mở trình duyệt + đăng nhập AMIS / portal. Gom 1 chỗ để khi web thật đổi giao diện chỉ sửa ở đây."""
from contextlib import contextmanager

from playwright.sync_api import Page, sync_playwright

from bot import config


@contextmanager
def browser_page():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=config.HEADLESS)
        try:
            yield b.new_page()
        finally:
            b.close()


def login_amis(page: Page) -> None:
    page.goto(f"{config.AMIS_URL}/orders")
    if "/login" in page.url:
        page.fill("input[name=user]", config.AMIS_USER)
        page.fill("input[name=password]", config.AMIS_PASS)
        page.click("#login")
        page.wait_for_url("**/orders")


def login_portal(page: Page) -> None:
    page.goto(f"{config.PORTAL_URL}/pos")
    if "/login" in page.url:
        page.fill("input[name=user]", config.PORTAL_USER)
        page.fill("input[name=password]", config.PORTAL_PASS)
        page.click("#login")
        page.wait_for_url("**/pos")


def num(text: str) -> float:
    """'1,250' -> 1250.0 (web hiển thị dấu phẩy ngăn nghìn)."""
    return float(text.strip().replace(",", ""))
