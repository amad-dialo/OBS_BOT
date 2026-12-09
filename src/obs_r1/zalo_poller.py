from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Awaitable, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

from obs_r1.zalo_intake import ZaloRawMessage


class ZaloPollerConfig(BaseModel):
    user_data_dir: Path = Field(default=Path(".zalo_profile"))
    download_dir: Path = Field(default=Path("downloads/zalo"))
    group_name: str = Field(default="OBS Giao Hàng")
    zalo_url: str = Field(default="https://chat.zalo.me/")
    poll_interval_minutes: int = 30
    work_start_hour: int = 6
    work_end_hour: int = 20
    timezone: str = "Asia/Ho_Chi_Minh"
    headless: bool = True


def _get_tz(tz_name: str) -> tzinfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if tz_name in ("Asia/Ho_Chi_Minh", "Asia/Bangkok"):
            return timezone(timedelta(hours=7), name="ICT")
        raise


def is_within_working_hours(
    now: Optional[datetime] = None,
    work_start_hour: int = 6,
    work_end_hour: int = 20,
    timezone_name: str = "Asia/Ho_Chi_Minh",
) -> bool:
    """Return True if `now` is within R1 polling hours (default 06:00–20:00 ICT, Mon–Sun)."""
    tz = _get_tz(timezone_name)
    current = now.astimezone(tz) if now else datetime.now(tz)
    return work_start_hour <= current.hour < work_end_hour


QrExpiredCallback = Callable[[Path], Awaitable[None]]


class ZaloWebPoller:
    """Playwright-based Zalo Web poller with persistent profile and QR-expiry detection.

    Install browser dependencies first:
        pip install -e ".[zalo]"
        playwright install chromium
    """

    # Selectors for Zalo Web UI (isolated here so DOM updates only touch one spot)
    QR_LOGIN_SELECTORS = (
        "canvas[class*='qr']",
        "div.qrcode",
        "text=Đăng nhập với mã QR",
        "text=Log in with QR code",
    )

    def __init__(
        self,
        config: ZaloPollerConfig,
        on_qr_expired: Optional[QrExpiredCallback] = None,
        seen_message_ids: Optional[set[str]] = None,
    ) -> None:
        self.config = config
        self.on_qr_expired = on_qr_expired
        self.seen_message_ids: set[str] = seen_message_ids if seen_message_ids is not None else set()

    async def check_qr_login_required(self, page) -> bool:
        """Detect if Zalo Web redirected to the QR code login screen."""
        for selector in self.QR_LOGIN_SELECTORS:
            try:
                locator = page.locator(selector).first
                if await locator.is_visible(timeout=1500):
                    return True
            except Exception:
                continue
        return False

    async def poll_once(self) -> list[ZaloRawMessage]:
        """Open persistent browser context, check session, and fetch unseen messages from target group."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is not installed. Run `pip install -e '.[zalo]' && playwright install chromium`."
            ) from exc

        self.config.user_data_dir.mkdir(parents=True, exist_ok=True)
        self.config.download_dir.mkdir(parents=True, exist_ok=True)

        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(self.config.user_data_dir),
                headless=self.config.headless,
            )
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto(self.config.zalo_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(3000)

                if await self.check_qr_login_required(page):
                    qr_path = self.config.download_dir / f"zalo_qr_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
                    await page.screenshot(path=str(qr_path))
                    if self.on_qr_expired is not None:
                        await self.on_qr_expired(qr_path)
                    return []

                return await self._scrape_group_messages(page)
            finally:
                await context.close()

    async def _scrape_group_messages(self, page) -> list[ZaloRawMessage]:
        """Navigate to the OBS Zalo group and download unseen photos + text captions.

        Selectors on Zalo Web change periodically; verify against your live DOM session
        when running initial login setup (`headless=False`).
        """
        search_box = page.locator("input#contact-search-input, input[placeholder*='Tìm kiếm']").first
        await search_box.click(timeout=10000)
        await search_box.fill(self.config.group_name)
        await page.wait_for_timeout(1500)

        group_item = page.locator(f"text={self.config.group_name}").first
        await group_item.click(timeout=10000)
        await page.wait_for_timeout(2000)

        msg_nodes = await page.locator("div.chat-item, div[data-id]").all()
        collected: list[ZaloRawMessage] = []
        tz = _get_tz(self.config.timezone)

        for node in msg_nodes:
            msg_id = await node.get_attribute("data-id")
            if not msg_id or msg_id in self.seen_message_ids:
                continue

            sender_id = (await node.get_attribute("data-sender-id")) or "unknown"
            text_content = (await node.inner_text()).strip() or None

            img_locators = await node.locator("img").all()
            downloaded_paths: list[str] = []
            for idx, img in enumerate(img_locators, start=1):
                src = await img.get_attribute("src")
                if not src or src.startswith("data:image/svg"):
                    continue
                out_file = self.config.download_dir / f"{msg_id}_img{idx}.png"
                try:
                    await img.screenshot(path=str(out_file))
                    downloaded_paths.append(str(out_file))
                except Exception:
                    continue

            self.seen_message_ids.add(msg_id)
            if text_content or downloaded_paths:
                collected.append(
                    ZaloRawMessage(
                        message_id=msg_id,
                        sender_id=sender_id,
                        timestamp=datetime.now(tz),
                        text=text_content,
                        image_paths=downloaded_paths,
                    )
                )

        return collected

    async def run_forever(
        self,
        on_messages: Callable[[list[ZaloRawMessage]], Awaitable[None]],
    ) -> None:
        """Poll Zalo Web every `poll_interval_minutes` during configured working hours."""
        interval_seconds = self.config.poll_interval_minutes * 60
        while True:
            if is_within_working_hours(
                work_start_hour=self.config.work_start_hour,
                work_end_hour=self.config.work_end_hour,
                timezone_name=self.config.timezone,
            ):
                messages = await self.poll_once()
                if messages:
                    await on_messages(messages)
            await asyncio.sleep(interval_seconds)
