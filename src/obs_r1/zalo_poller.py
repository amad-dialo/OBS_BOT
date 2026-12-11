from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

from obs_r1.state_store import SQLiteStateStore
from obs_r1.zalo_intake import ZaloRawMessage

logger = logging.getLogger(__name__)

_TIME_ONLY_RE = re.compile(r"^(?P<hour>\d{1,2}):(?P<minute>\d{2})$")
_YESTERDAY_TIME_RE = re.compile(
    r"^(?:hôm\s*qua|hom\s*qua|yesterday)\s*(?:lúc|at)?\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})$",
    re.IGNORECASE,
)
_DMY_TIME_RE = re.compile(
    r"^(?P<day>\d{1,2})[/-](?P<month>\d{1,2})(?:[/-](?P<year>\d{2,4}))?\s*(?:lúc|at|,)?\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})$",
    re.IGNORECASE,
)

_THUMB_QUERY_KEYS = {"w", "h", "width", "height", "quality", "q", "resize", "thumb"}

_BOOTSTRAP_READY_JS = """() =>
    location.hostname.includes('id.zalo.me') ||
    !!document.querySelector('#backupModal') ||
    !!document.querySelector("canvas[class*='qr'], div.qrcode, div[class*='qrcode']") ||
    !!document.querySelector("input#contact-search-input, input[placeholder*='Tìm kiếm'], input[placeholder*='Tìm'], input[placeholder*='Search']")"""


def _try_lock_fd(fd: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    else:
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def _unlock_and_close_fd(fd: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@asynccontextmanager
async def acquire_profile_lock(
    user_data_dir: Path,
    timeout_seconds: float = 90.0,
    poll_interval: float = 0.25,
) -> AsyncIterator[Path]:
    """Serialize Playwright launches sharing `user_data_dir` across processes via an OS file lock."""
    resolved = user_data_dir.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    lock_path = resolved.parent / f"{resolved.name}.lock"

    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    if os.fstat(fd).st_size == 0:
        os.write(fd, b"0")

    deadline = time.monotonic() + timeout_seconds
    locked = False
    try:
        while True:
            if _try_lock_fd(fd):
                locked = True
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out after {timeout_seconds:.0f}s waiting for Zalo profile lock {lock_path}"
                )
            await asyncio.sleep(poll_interval)
        yield lock_path
    finally:
        if locked:
            _unlock_and_close_fd(fd)
        else:
            os.close(fd)


class ZaloNeedsHumanError(RuntimeError):
    """Zalo Web is stuck in a state the bot must not fix on its own (e.g. would need 'Xóa dữ liệu')."""


async def recover_backup_modal_if_present(page) -> bool:
    """Click 'Tải lại' on Zalo Web's #backupModal recovery dialog.

    Never clicks 'Xóa dữ liệu': that wipes Zalo Web's local data in the browser (with CDP this is the user's
    own Chrome). If 'Tải lại' does not clear the dialog, raise ZaloNeedsHumanError so a person decides.
    """
    modal = page.locator("#backupModal").first
    try:
        if not await modal.is_visible(timeout=1000):
            return False
    except Exception:
        return False

    try:
        modal_text = (await modal.inner_text()).strip().replace("\n", " | ")
    except Exception:
        modal_text = "#backupModal"
    logger.warning("Zalo Web showed recovery dialog: %s — clicking 'Tải lại'...", modal_text[:200])

    reload_btn = page.locator(".zl-modal__footer div.z--btn--v2:has-text('Tải lại')").first
    try:
        if await reload_btn.is_visible(timeout=2000):
            await reload_btn.click(timeout=5000)
            await page.wait_for_timeout(2000)
            try:
                await page.wait_for_function(_BOOTSTRAP_READY_JS, timeout=20000)
            except Exception:
                pass
    except Exception as exc:
        logger.warning("Failed clicking 'Tải lại' on Zalo recovery modal: %s", exc)

    try:
        still_broken = await modal.is_visible(timeout=1500)
    except Exception:
        still_broken = False

    if still_broken:
        logger.error("Zalo Web recovery dialog persisted after 'Tải lại'. NOT clicking 'Xóa dữ liệu' — needs a person.")
        raise ZaloNeedsHumanError(
            "Zalo Web vẫn hiện hộp thoại khôi phục sau khi bấm 'Tải lại'. Bot KHÔNG tự bấm 'Xóa dữ liệu' "
            "(sẽ xoá dữ liệu Zalo Web trên trình duyệt). Mở Zalo Web và tự xử lý, rồi chạy lại."
        )
    return True


def _norm_ws(s: Optional[str]) -> str:
    return " ".join((s or "").replace("\xa0", " ").split())


def group_title_matches(title_text: Optional[str], group: str) -> bool:
    """True only if one LINE of the chat header equals the group name exactly (after whitespace normalising).
    'OBS Test' must not match 'OBS Test cũ' or 'Khách – OBS Test'."""
    target = _norm_ws(group)
    return bool(target) and any(_norm_ws(line) == target for line in (title_text or "").splitlines())


def group_trailer_matches(trailer: Optional[str], group: str) -> bool:
    """#richInput data-trailer looks like 'Nhập @, tin nhắn tới OBS Test' -> compare the part after 'tới'/'to'."""
    m = re.search(r"(?:tới|to)\s+(.+)$", _norm_ws(trailer), re.I)
    return bool(m) and m.group(1).strip() == _norm_ws(group)




async def is_group_open(page, group: str) -> bool:
    """Exact check that the open conversation is `group` (header line, or #richInput data-trailer)."""
    try:
        header = page.locator("header, #header, .header-title").first
        if await header.count() and group_title_matches(await header.inner_text(timeout=2000), group):
            return True
    except Exception:
        pass
    try:
        if group_trailer_matches(await page.locator("#richInput").first.get_attribute("data-trailer"), group):
            return True
    except Exception:
        pass
    return False


async def open_exact_group(page, group: str) -> None:
    """Click the search result whose name is EXACTLY `group`, then verify. Never guesses a near match."""
    # innerText (not textContent) keeps line breaks between the name and the last-message preview,
    # so we can require one whole line to equal the group name.
    items = page.locator("div[id^='group-item-'], div.conv-item, p.contact")
    try:
        await items.first.wait_for(state="visible", timeout=5000)
    except Exception:
        pass
    for i in range(min(await items.count(), 30)):
        item = items.nth(i)
        try:
            if not await item.is_visible() or not group_title_matches(await item.inner_text(timeout=1000), group):
                continue
            await item.click(timeout=5000)
            await page.wait_for_timeout(2500)
            if await is_group_open(page, group):
                return
        except Exception:
            continue
    raise RuntimeError(
        f"Không mở được đúng nhóm Zalo {group!r} (tên phải khớp chính xác). Dừng, không đọc/gửi nhóm khác."
    )



_HEADLESS_UA_CACHE: dict[str, str] = {}


async def launch_zalo_context(p, user_data_dir: Path, headless: bool):
    """Launch a persistent Chromium context that Zalo accepts in BOTH modes.

    Playwright's default headless uses a separate 'headless shell' binary whose user agent says
    'HeadlessChrome' — Zalo then treats the saved session as invalid and asks for the QR again.
    In headless mode we therefore use the FULL Chromium binary (channel='chromium', new headless mode)
    and replace 'HeadlessChrome' with 'Chrome' in the user agent, so it looks like the window you scanned with.
    """
    if not headless:
        return await p.chromium.launch_persistent_context(user_data_dir=str(user_data_dir), headless=False)

    key = str(user_data_dir)
    kwargs = dict(user_data_dir=str(user_data_dir), headless=True, channel="chromium",
                  viewport={"width": 1366, "height": 900}, locale="vi-VN")
    ua = _HEADLESS_UA_CACHE.get(key)
    if ua is None:
        ctx = await p.chromium.launch_persistent_context(**kwargs)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        raw_ua = await page.evaluate("navigator.userAgent")
        ua = raw_ua.replace("HeadlessChrome", "Chrome")
        _HEADLESS_UA_CACHE[key] = ua
        if ua == raw_ua:
            return ctx
        await ctx.close()
    return await p.chromium.launch_persistent_context(user_agent=ua, **kwargs)


class ZaloPollerConfig(BaseModel):
    user_data_dir: Path = Field(default=Path(".zalo_profile"))
    download_dir: Path = Field(default=Path("downloads/zalo"))
    state_db_path: Path = Field(default=Path("obs_r1_state.db"))
    group_name: str = Field(default="OBS Giao Hàng")
    zalo_url: str = Field(default="https://chat.zalo.me/")
    poll_interval_minutes: int = 30
    work_start_hour: int = 6
    work_end_hour: int = 20
    timezone: str = "Asia/Ho_Chi_Minh"
    headless: bool = True
    cdp_url: Optional[str] = None
    auto_click_sync: bool = False
    wait_for_login_seconds: int = 0
    dump_dom_path: Optional[Path] = None
    max_error_backoff_seconds: int = 900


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


def parse_zalo_timestamp(
    raw_time: Optional[str],
    reference_date: Optional[date] = None,
    timezone_name: str = "Asia/Ho_Chi_Minh",
) -> Optional[datetime]:
    """Parse Zalo Web message timestamps (epoch ms/s, ISO-8601, '08:42', 'Hôm qua 08:42', '10/12 08:42')."""
    if not raw_time:
        return None
    text = raw_time.strip()
    if not text:
        return None

    tz = _get_tz(timezone_name)
    ref_day = reference_date or datetime.now(tz).date()

    # 1. Epoch seconds or milliseconds (e.g., data-time="1765330920000")
    if re.fullmatch(r"\d{10,13}", text):
        num = int(text)
        if len(text) == 13:
            num_sec = num / 1000.0
        else:
            num_sec = float(num)
        return datetime.fromtimestamp(num_sec, tz=timezone.utc).astimezone(tz)

    # 2. ISO-8601 string
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    except ValueError:
        pass

    # 3. "HH:MM" paired with day separator / today
    m = _TIME_ONLY_RE.match(text)
    if m:
        return datetime(ref_day.year, ref_day.month, ref_day.day, int(m.group("hour")), int(m.group("minute")), tzinfo=tz)

    # 4. "Hôm qua 08:42" / "Yesterday 08:42"
    m = _YESTERDAY_TIME_RE.match(text)
    if m:
        yday = ref_day - timedelta(days=1)
        return datetime(yday.year, yday.month, yday.day, int(m.group("hour")), int(m.group("minute")), tzinfo=tz)

    # 5. "10/12 08:42" or "10/12/2026 08:42"
    m = _DMY_TIME_RE.match(text)
    if m:
        day = int(m.group("day"))
        month = int(m.group("month"))
        year_str = m.group("year")
        year = int(year_str) if year_str else ref_day.year
        if year < 100:
            year += 2000
        try:
            return datetime(year, month, day, int(m.group("hour")), int(m.group("minute")), tzinfo=tz)
        except ValueError:
            return None

    return None


def _strip_thumbnail_params(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.query:
        return url
    filtered = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k.lower() not in _THUMB_QUERY_KEYS]
    return urlunparse(parsed._replace(query=urlencode(filtered)))


def _ext_from_content_type(content_type: Optional[str], fallback_url: str) -> str:
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct == "image/jpeg":
            return ".jpg"
        if ct == "image/png":
            return ".png"
        if ct == "image/webp":
            return ".webp"
    path_lower = urlparse(fallback_url).path.lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        if path_lower.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    return ".jpg"


QrExpiredCallback = Callable[[Path], Awaitable[None]]
PollErrorCallback = Callable[[Exception, int], Awaitable[None]]


class ZaloWebPoller:
    """Playwright-based Zalo Web poller with persistent profile, SQLite dedup, full-res download, and resilient loop.

    NOTE: Zalo Web DOM selectors change periodically. Run once with `headless=False`
    against your live Zalo Web session to verify login and group selectors.
    """

    QR_LOGIN_SELECTORS = (
        "canvas[class*='qr']",
        "div.qrcode",
        "div[class*='qrcode']",
        "img[alt*='QR']",
        "text=Đăng nhập qua mã QR",
        "text=Đăng nhập với mã QR",
        "text=Quét mã QR",
        "text=Log in with QR code",
        "text=Scan QR",
    )

    SEARCH_INPUT_SELECTOR = (
        "input#contact-search-input, "
        "input[placeholder*='Tìm kiếm'], "
        "input[placeholder*='Tìm'], "
        "input[placeholder*='Search']"
    )

    VIEWER_IMG_SELECTORS = (
        "img.zimg-el:not(.fit_contain)",
        "img.image-show__img",
        "img[class*='viewer']",
        "div.image-viewer img",
    )

    def __init__(
        self,
        config: ZaloPollerConfig,
        state_store: Optional[SQLiteStateStore] = None,
        on_qr_expired: Optional[QrExpiredCallback] = None,
        on_poll_error: Optional[PollErrorCallback] = None,
        seen_message_ids: Optional[set[str]] = None,
    ) -> None:
        self.config = config
        self.state_store = state_store if state_store is not None else SQLiteStateStore(config.state_db_path)
        self.on_qr_expired = on_qr_expired
        self.on_poll_error = on_poll_error
        self.seen_message_ids: set[str] = (
            set(seen_message_ids) if seen_message_ids is not None else self.state_store.load_seen_ids()
        )
        self.image_source_names: dict[str, str] = {}

    async def check_qr_login_required(self, page) -> bool:
        """Detect if Zalo Web redirected to the QR code login screen."""
        if "id.zalo.me" in (page.url or ""):
            return True
        for selector in self.QR_LOGIN_SELECTORS:
            try:
                locator = page.locator(selector).first
                if await locator.is_visible(timeout=1500):
                    return True
            except Exception:
                continue
        return False

    async def _fetch_blob_bytes(self, page, blob_url: str) -> Optional[tuple[bytes, str]]:
        """Read a browser `blob:` URL directly in the page context."""
        try:
            res = await page.evaluate(
                """async (u) => {
                    const resp = await fetch(u);
                    const blob = await resp.blob();
                    const ct = resp.headers.get('content-type') || blob.type || '';
                    const b64 = await new Promise((resolve, reject) => {
                        const reader = new FileReader();
                        reader.onloadend = () => {
                            const s = String(reader.result || '');
                            const comma = s.indexOf(',');
                            resolve(comma >= 0 ? s.slice(comma + 1) : '');
                        };
                        reader.onerror = reject;
                        reader.readAsDataURL(blob);
                    });
                    return { b64, ct };
                }""",
                blob_url,
            )
            if res and res.get("b64"):
                return base64.b64decode(res["b64"]), res.get("ct", "")
        except Exception as exc:
            logger.warning("Failed to read blob URL %s: %s", blob_url, exc)
        return None

    async def _download_original_image(self, page, context, img_locator, out_stem: Path) -> Optional[str]:
        """Download full-resolution original image bytes (HD viewer / blob / HTTP) instead of thumbnail screenshots."""
        candidate_url: Optional[str] = None
        for attr in ("data-original", "data-src", "src"):
            val = await img_locator.get_attribute(attr)
            if val and not val.startswith("data:image/svg"):
                candidate_url = val
                break

        # Open Zalo's lightbox viewer (force=True bypasses corner reaction/HD overlay)
        viewer_url: Optional[str] = None
        viewer_opened = False
        try:
            await img_locator.click(force=True, timeout=3000)
            await page.wait_for_timeout(1500)
            viewer_opened = True
            for selector in self.VIEWER_IMG_SELECTORS:
                viewer_img = page.locator(selector).first
                if await viewer_img.is_visible(timeout=1200):
                    viewer_url = await viewer_img.get_attribute("src")
                    break
            if not viewer_url:
                viewer_url = await page.evaluate(
                    """() => {
                        const imgs = Array.from(document.querySelectorAll('img')).filter(i => i.naturalWidth >= 400);
                        if (!imgs.length) return null;
                        imgs.sort((a, b) => (b.naturalWidth * b.naturalHeight) - (a.naturalWidth * a.naturalHeight));
                        return imgs[0].src || null;
                    }"""
                )
        except Exception:
            pass

        raw_fetch_url = viewer_url or (_strip_thumbnail_params(candidate_url) if candidate_url else None)

        try:
            # 1. Handle Zalo Web `blob:` URLs while viewer is still open (closing revokes the blob)
            if raw_fetch_url and raw_fetch_url.startswith("blob:"):
                blob_res = await self._fetch_blob_bytes(page, raw_fetch_url)
                if blob_res:
                    body, ct = blob_res
                    ext = _ext_from_content_type(ct, raw_fetch_url)
                    out_path = out_stem.with_suffix(ext)
                    out_path.write_bytes(body)
                    return str(out_path)
        finally:
            if viewer_opened:
                try:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(300)
                except Exception:
                    pass

        # 2. Handle HTTP/HTTPS URLs (including relative URLs like `/zalo/img/...`)
        fetch_url = urljoin(page.url, raw_fetch_url) if raw_fetch_url else None
        if fetch_url and fetch_url.startswith(("http://", "https://")):
            try:
                resp = await context.request.get(fetch_url, timeout=20000)
                if resp.ok:
                    body = await resp.body()
                    if body:
                        ext = _ext_from_content_type(resp.headers.get("content-type"), fetch_url)
                        out_path = out_stem.with_suffix(ext)
                        out_path.write_bytes(body)
                        self.image_source_names[str(out_path)] = Path(urlparse(fetch_url).path).name
                        return str(out_path)
            except Exception as exc:
                logger.warning("Original image HTTP fetch failed for %s (%s); falling back to screenshot.", fetch_url, exc)

        # 3. Fallback to element screenshot only if original URL fetch failed
        try:
            fallback_path = out_stem.with_suffix(".png")
            await img_locator.screenshot(path=str(fallback_path))
            if fetch_url:
                self.image_source_names[str(fallback_path)] = Path(urlparse(fetch_url).path).name
            return str(fallback_path)
        except Exception as exc:
            logger.warning("Failed both original fetch and fallback screenshot for %s: %s", out_stem.name, exc)
            return None

    async def poll_once(self) -> list[ZaloRawMessage]:
        """Open persistent browser context, check session, and fetch unseen messages from target group."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is not installed. Run `pip install -e '.[zalo]' && playwright install chromium`."
            ) from exc

        self.image_source_names = {}
        self.config.download_dir.mkdir(parents=True, exist_ok=True)
        if not self.config.cdp_url:
            self.config.user_data_dir.mkdir(parents=True, exist_ok=True)

        async with async_playwright() as p:
            if self.config.cdp_url:
                browser = await p.chromium.connect_over_cdp(self.config.cdp_url)
                if not browser.contexts:
                    raise RuntimeError(f"No browser contexts found via CDP at {self.config.cdp_url}")
                context = browser.contexts[0]
                existing_zalo = next(
                    (pg for pg in context.pages if "zalo.me" in (pg.url or "")),
                    None,
                )
                created_page = None
                try:
                    if existing_zalo is not None:
                        page = existing_zalo
                    else:
                        created_page = await context.new_page()
                        page = created_page
                        await page.goto(self.config.zalo_url, wait_until="domcontentloaded", timeout=30000)

                    return await self._prepare_and_scrape(page, context)
                finally:
                    if created_page is not None:
                        await created_page.close()
            else:
                async with acquire_profile_lock(self.config.user_data_dir):
                    context = await launch_zalo_context(p, self.config.user_data_dir, self.config.headless)
                    try:
                        page = context.pages[0] if context.pages else await context.new_page()
                        if not self.config.headless:
                            await page.bring_to_front()
                        await page.goto(self.config.zalo_url, wait_until="domcontentloaded", timeout=30000)
                        return await self._prepare_and_scrape(page, context)
                    finally:
                        await context.close()

    async def _prepare_and_scrape(self, page, context) -> list[ZaloRawMessage]:
        # Wait for Zalo Web bootstrap ("Đang đăng nhập...") to settle to QR login, recovery modal, or chat UI
        try:
            await page.wait_for_function(_BOOTSTRAP_READY_JS, timeout=45000)
        except Exception:
            await page.wait_for_timeout(3000)

        await recover_backup_modal_if_present(page)

        if await self.check_qr_login_required(page):
            qr_path = self.config.download_dir / f"zalo_qr_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            await page.screenshot(path=str(qr_path))
            if self.on_qr_expired is not None:
                await self.on_qr_expired(qr_path)
            if self.config.wait_for_login_seconds <= 0:
                return []
            logger.info(
                "Waiting up to %ds for manual QR scan in browser...",
                self.config.wait_for_login_seconds,
            )
            await page.wait_for_function(
                "() => !location.hostname.includes('id.zalo.me')",
                timeout=self.config.wait_for_login_seconds * 1000,
            )
            await page.wait_for_timeout(4000)

        try:
            return await self._scrape_group_messages(page, context)
        except Exception:
            if self.config.dump_dom_path is not None:
                await self._dump_dom_diagnostic(page, self.config.dump_dom_path)
            raise

    async def _scrape_group_messages(self, page, context) -> list[ZaloRawMessage]:
        """Navigate to the OBS Zalo group, extract message timestamps, and download full-res photos."""
        already_in_group = False
        try:
            header_loc = page.locator("header, #header, .header-title").first
            mv_loc = page.locator("#messageViewContainer").first
            if await header_loc.count() > 0 and await mv_loc.is_visible(timeout=800):
                header_txt = await header_loc.inner_text()
                if group_title_matches(header_txt, self.config.group_name):
                    already_in_group = True
        except Exception:
            already_in_group = False

        if not already_in_group:
            search_box = page.locator(self.SEARCH_INPUT_SELECTOR).first
            await search_box.click(timeout=15000)
            await search_box.fill(self.config.group_name)
            await page.wait_for_timeout(1800)

            await open_exact_group(page, self.config.group_name)


        # Scope strictly to chat bubbles so nested UI controls (reaction buttons, overlays) are never scraped
        msg_nodes = []
        chat_container = page.locator("#messageViewContainer, #chat").first
        if await chat_container.count() > 0:
            # Wait briefly for lazy-loaded photo <img> elements (LQIP -> zimg-el) to finish mounting
            try:
                if await chat_container.locator(".photo-message-v2, .img-msg-v2").count() > 0:
                    await chat_container.locator("img.zimg-el").first.wait_for(state="visible", timeout=6000)
            except Exception:
                pass
            msg_nodes = await chat_container.locator("div[id^='bb_msg_id_'], div.chat-item").all()
            if not msg_nodes:
                try:
                    sync_btn = chat_container.locator("text=Đồng bộ ngay").first
                    if await sync_btn.is_visible(timeout=1000):
                        if self.config.auto_click_sync:
                            logger.info("Clicking 'Đồng bộ ngay' in %r...", self.config.group_name)
                            await sync_btn.click(timeout=5000)
                            await page.wait_for_timeout(3500)
                            msg_nodes = await chat_container.locator("div[id^='bb_msg_id_'], div.chat-item").all()
                        else:
                            logger.warning(
                                "Zalo Web chat %r shows 'Đồng bộ ngay' (no synced messages in this browser session yet).",
                                self.config.group_name,
                            )
                except Exception:
                    pass
        else:
            msg_nodes = await page.locator("div.chat-item").all()

        if not msg_nodes and self.config.dump_dom_path is not None:
            await self._dump_dom_diagnostic(page, self.config.dump_dom_path)

        collected: list[ZaloRawMessage] = []
        tz = _get_tz(self.config.timezone)
        current_day_ref = datetime.now(tz).date()

        for idx_node, node in enumerate(msg_nodes):
            msg_id = (
                (await node.get_attribute("data-id"))
                or (await node.get_attribute("data-qid"))
                or (await node.get_attribute("id"))
            )
            if not msg_id or msg_id in self.seen_message_ids or self.state_store.has_seen(msg_id):
                continue

            sender_id = (
                (await node.get_attribute("data-sender-id"))
                or (await node.get_attribute("data-uid"))
                or "unknown"
            )

            # Extract real message send timestamp from DOM attribute or time label
            raw_time = (await node.get_attribute("data-time")) or (await node.get_attribute("data-timestamp"))
            if not raw_time:
                try:
                    time_el = node.locator("span.card-send-time__sendTime, span[class*='sendTime'], time").first
                    if await time_el.count() > 0:
                        raw_time = (await time_el.inner_text()).strip()
                except Exception:
                    raw_time = None

            msg_ts = parse_zalo_timestamp(raw_time, reference_date=current_day_ref, timezone_name=self.config.timezone)
            if msg_ts is None:
                logger.warning("Could not parse Zalo timestamp (%r) for msg %s; falling back to now.", raw_time, msg_id)
                msg_ts = datetime.now(tz)

            # Extract real text only (skip reaction-bar emojis & timestamps on real Zalo bubbles)
            is_real_bubble = msg_id.startswith("bb_msg_id_")
            text_content: Optional[str] = None
            try:
                text_el = node.locator(
                    "div.text, span.text, div[class*='message-text'], span[data-id='txt_msg'], "
                    "div[data-id='txt_msg'], .card-text, .photo-caption"
                ).first
                if await text_el.count() > 0:
                    text_content = (await text_el.inner_text()).strip() or None
                elif not is_real_bubble:
                    text_content = (await node.inner_text()).strip() or None
            except Exception:
                text_content = None

            img_locators = await node.locator("img").all()
            downloaded_paths: list[str] = []
            for idx, img in enumerate(img_locators, start=1):
                src = await img.get_attribute("src")
                cls = (await img.get_attribute("class")) or ""
                if not src or src.startswith("data:image/svg"):
                    continue
                if any(tok in cls.lower() for tok in ("avatar", "react", "emoji")) or "avatar" in src.lower():
                    continue
                try:
                    box = await img.bounding_box()
                    if box and box["width"] < 60 and box["height"] < 60:
                        continue
                except Exception:
                    pass
                out_stem = self.config.download_dir / f"{msg_id}_img{idx}"
                saved_path = await self._download_original_image(page, context, img, out_stem)
                if saved_path:
                    downloaded_paths.append(saved_path)

            if text_content or downloaded_paths:
                self.seen_message_ids.add(msg_id)
                self.state_store.mark_seen(msg_id, sender_id=sender_id, sent_at=msg_ts)
                collected.append(
                    ZaloRawMessage(
                        message_id=msg_id,
                        sender_id=sender_id,
                        timestamp=msg_ts,
                        text=text_content,
                        image_paths=downloaded_paths,
                    )
                )

        if not collected and self.config.dump_dom_path is not None:
            await self._dump_dom_diagnostic(page, self.config.dump_dom_path)

        return collected

    async def _dump_dom_diagnostic(self, page, dump_path: Path) -> None:
        """Save lightweight DOM diagnostics if live Zalo Web selectors need inspection."""
        try:
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            info = await page.evaluate(
                """() => {
                    const container = document.querySelector('#messageViewContainer') || document.querySelector('#chat') || document.body;
                    const html = container ? container.innerHTML.slice(0, 40000) : '';
                    return {
                        url: location.href,
                        title: document.title,
                        dataIds: document.querySelectorAll('[data-id]').length,
                        chatItems: document.querySelectorAll('.chat-item').length,
                        bbMsgs: document.querySelectorAll('[id^="bb_msg_id_"]').length,
                        htmlPreview: html
                    };
                }"""
            )
            import json
            dump_path.write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
            logger.info("Saved DOM diagnostic to %s", dump_path)
        except Exception as exc:
            logger.warning("Failed to dump DOM diagnostic: %s", exc)

    async def run_forever(
        self,
        on_messages: Callable[[list[ZaloRawMessage]], Awaitable[None]],
        *,
        max_iterations: Optional[int] = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Resilient polling loop: logs & backs off on errors instead of crashing."""
        base_interval = self.config.poll_interval_minutes * 60
        consecutive_errors = 0
        iterations = 0

        while max_iterations is None or iterations < max_iterations:
            iterations += 1
            delay_seconds = float(base_interval)

            try:
                if is_within_working_hours(
                    work_start_hour=self.config.work_start_hour,
                    work_end_hour=self.config.work_end_hour,
                    timezone_name=self.config.timezone,
                ):
                    messages = await self.poll_once()
                    if messages:
                        await on_messages(messages)
                consecutive_errors = 0
            except Exception as exc:
                consecutive_errors += 1
                delay_seconds = float(
                    min(
                        self.config.max_error_backoff_seconds,
                        30 * (2 ** (consecutive_errors - 1)),
                    )
                )
                logger.exception(
                    "Zalo poll cycle failed (consecutive_errors=%d); retrying in %.0fs",
                    consecutive_errors,
                    delay_seconds,
                )
                if self.on_poll_error is not None:
                    try:
                        await self.on_poll_error(exc, consecutive_errors)
                    except Exception:
                        logger.exception("on_poll_error callback itself raised an exception.")

            if max_iterations is not None and iterations >= max_iterations:
                break
            await sleep_fn(delay_seconds)
