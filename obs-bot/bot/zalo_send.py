"""Gửi ảnh phiếu (vẽ bằng mock/generate.py) VÀO Zalo Web THẬT, để thử cả luồng Zalo -> poller -> inbox -> R1.

Chỉ dùng cho NHÓM TEST (mặc định "OBS Test"), không bao giờ gửi vào nhóm thật với khách.

Cách nối vào Zalo (giống scripts/run_zalo_live.py của repo R1):
  1. --cdp-url http://127.0.0.1:9222  -> dùng Chrome Minh ĐANG MỞ (mở Chrome với --remote-debugging-port=9222)
  2. nếu không nối được CDP           -> tự mở Chromium với profile đã lưu (../.zalo_profile), lần đầu quét QR

Zalo Web không cho kèm caption vào ảnh như app điện thoại -> bot gửi ẢNH trước, rồi gửi CAPTION thành 1 tin chữ
ngay sau (cùng người gửi, cách vài giây). R1 (group_zalo_messages) tự ghép caption gửi riêng trong ±120 giây.

Chạy tay:
  python -m bot.zalo_send --group "OBS Test" --caption "8412-10/12" mock/data/outgoing/T4204009150_p1.png
Lỗi -> chụp màn hình data/zalo_send_error.png + DOM data/zalo_send_dom.html để gửi lại cho Claude sửa selector.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import mimetypes
import os
import sys
import urllib.request
from pathlib import Path

from bot import config

sys.path.insert(0, config.R1_SRC)
from obs_r1.zalo_poller import acquire_profile_lock, recover_backup_modal_if_present  # noqa: E402

GROUP = "OBS Test"
CDP = "http://127.0.0.1:9222"
ZALO_URL = os.environ.get("ZALO_URL", "https://chat.zalo.me/")
PROFILE = config.ROOT.parent / ".zalo_profile"   # cùng profile với poller R1 -> quét QR 1 lần dùng chung

SEARCH = ("input#contact-search-input, input[placeholder*='Tìm kiếm'], input[placeholder*='Tìm'], "
          "input[placeholder*='Search']")
CHAT_INPUT = "#richInput, div#chatInput [contenteditable='true'], div[contenteditable='true'][id*='input' i], " \
             "footer div[contenteditable='true'], div[contenteditable='true']"
SENT_PHOTO = ".photo-message-v2, .img-msg-v2, img.zimg-el"


def cdp_alive(url: str) -> bool:
    try:
        urllib.request.urlopen(url.rstrip("/") + "/json/version", timeout=2)
        return True
    except Exception:  # noqa: BLE001
        return False


def _norm_ws(s: str | None) -> str:
    return " ".join((s or "").replace("\xa0", " ").split())


async def _is_group_open(page, group: str) -> bool:
    target = _norm_ws(group)
    try:
        header = page.locator("header, #header, .header-title").first
        if await header.count() and target in _norm_ws(await header.inner_text(timeout=2000)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        trailer = await page.locator("#richInput").first.get_attribute("data-trailer")
        if target in _norm_ws(trailer):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def open_group(page, group: str) -> None:
    """Mở đúng nhóm theo TÊN CHÍNH XÁC. Không tìm thấy -> dừng (không đoán, tránh gửi nhầm nhóm)."""
    try:  # Đang đứng sẵn trong nhóm?
        if await _is_group_open(page, group) and await page.locator("#messageViewContainer").first.is_visible(timeout=800):
            return
    except Exception:  # noqa: BLE001
        pass
    box = page.locator(SEARCH).first
    await box.click(timeout=15000)
    await box.fill(group)
    await page.wait_for_timeout(1800)
    for sel in (f"div[id^='group-item-']:has-text('{group}')", f"div.conv-item:has-text('{group}')",
                f"p.contact:text-is('{group}')", f"text='{group}'"):
        loc = page.locator(sel).first
        try:
            if await loc.is_visible(timeout=2500):
                await loc.click(timeout=5000)
                await page.wait_for_timeout(2500)
                if not await _is_group_open(page, group):
                    raise RuntimeError(f"Mở nhầm hội thoại (tiêu đề không có {group!r}) -> dừng, không gửi.")
                return
        except RuntimeError:
            raise
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError(f"Không thấy nhóm {group!r} trong Zalo. Tạo nhóm test tên đúng như vậy rồi chạy lại.")


async def _find_image_file_input(page):
    inputs = page.locator("input[type='file']")
    n = await inputs.count()
    for i in range(n):  # ưu tiên ô chọn ẢNH (accept có image), tránh ô gửi file thường
        acc = (await inputs.nth(i).get_attribute("accept")) or ""
        if "image" in acc:
            return inputs.nth(i)
    return inputs.first if n else None


async def _paste_images_to_chat(page, files: list[Path]) -> None:
    box = page.locator(CHAT_INPUT).first
    await box.click(timeout=10000)
    payload = [
        {
            "name": f.name,
            "mime": mimetypes.guess_type(f.name)[0] or "image/png",
            "b64": base64.b64encode(f.read_bytes()).decode("ascii"),
        }
        for f in files
    ]
    await page.evaluate(
        """(items) => {
            const box = document.querySelector('#richInput') ||
                        document.querySelector("[contenteditable='true']");
            if (!box) throw new Error('Missing #richInput for paste');
            box.focus();
            const dt = new DataTransfer();
            for (const it of items) {
                const raw = atob(it.b64);
                const bytes = new Uint8Array(raw.length);
                for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
                dt.items.add(new File([bytes], it.name, { type: it.mime }));
            }
            const ev = new ClipboardEvent('paste', {
                bubbles: true,
                cancelable: true,
                clipboardData: dt,
            });
            box.dispatchEvent(ev);
        }""",
        payload,
    )
    await page.wait_for_timeout(800)


async def send_images(page, files: list[Path]) -> None:
    before_count = await page.locator(SENT_PHOTO).count()
    bubbles = page.locator("div[id^='bb_msg_id_']")
    before_last_id = await bubbles.last.get_attribute("id") if await bubbles.count() else None

    file_strs = [str(f) for f in files]
    target = await _find_image_file_input(page)
    uploaded = False

    if target is not None:
        await target.set_input_files(file_strs)
        uploaded = True
    else:
        photo_btn = page.locator(
            "[icon='Photo_24_Line'], [data-translate-title='STR_SEND_PHOTO'], [title='Gửi hình ảnh']"
        ).first
        if await photo_btn.count() and await photo_btn.is_visible(timeout=3000):
            try:
                async with page.expect_file_chooser(timeout=5000) as fc_info:
                    await photo_btn.click(timeout=5000)
                fc = await fc_info.value
                await fc.set_files(file_strs)
                uploaded = True
            except Exception:  # noqa: BLE001
                target = await _find_image_file_input(page)
                if target is not None:
                    await target.set_input_files(file_strs)
                    uploaded = True
                else:
                    for sub_sel in (":text-is('Chọn ảnh')", ":text-is('Chọn hình ảnh')"):
                        sub = page.locator(sub_sel).first
                        try:
                            if await sub.is_visible(timeout=1200):
                                async with page.expect_file_chooser(timeout=5000) as fc_info:
                                    await sub.click(timeout=3000)
                                fc = await fc_info.value
                                await fc.set_files(file_strs)
                                uploaded = True
                                break
                        except Exception:  # noqa: BLE001
                            continue

    if not uploaded:
        await _paste_images_to_chat(page, files)

    # Một số bản Zalo hiện hộp xem trước có nút Gửi (hoặc cần nhấn Enter sau khi dán)
    sent_clicked = False
    for sel in (
        "button:has-text('Gửi')",
        "div.z--btn--v2:has-text('Gửi')",
        "div[role='button']:has-text('Gửi')",
        "button:has-text('Send')",
    ):
        btn = page.locator(sel).last
        try:
            if await btn.is_visible(timeout=1200):
                await btn.click()
                sent_clicked = True
                break
        except Exception:  # noqa: BLE001
            pass
    if not sent_clicked and not uploaded:
        await page.keyboard.press("Enter")

    # Chờ ảnh hiện trong khung chat (tải lên xong)
    for _ in range(60):
        cur_count = await page.locator(SENT_PHOTO).count()
        cur_last_id = await bubbles.last.get_attribute("id") if await bubbles.count() else None
        if cur_count > before_count or (cur_last_id and cur_last_id != before_last_id):
            await page.wait_for_timeout(1500)
            return
        await page.wait_for_timeout(500)
    print("  ! Không xác nhận được ảnh đã lên (có thể vẫn đang tải). Kiểm tra trong Zalo.")


async def send_text(page, text: str) -> None:
    box = page.locator(CHAT_INPUT).first
    await box.click(timeout=10000)
    await page.keyboard.type(text, delay=20)
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(1200)


async def _send_on_page(page, files: list[Path], caption: str | None, group: str, wait_login: int, headless: bool) -> None:
    if not headless:
        await page.bring_to_front()
    await recover_backup_modal_if_present(page)
    try:
        await page.wait_for_selector(SEARCH, timeout=45000)
    except Exception as exc:  # noqa: BLE001
        await recover_backup_modal_if_present(page)
        if await page.locator(SEARCH).count() == 0:
            if headless or wait_login <= 0:
                raise RuntimeError(
                    "Phiên Zalo Web đã hết hạn (yêu cầu quét lại mã QR). Hãy đăng nhập lại Zalo Web cho .zalo_profile."
                ) from exc
            print(f"Zalo chưa đăng nhập: quét mã QR trong cửa sổ trình duyệt (chờ tối đa {wait_login} giây)...")
            await page.wait_for_selector(SEARCH, timeout=wait_login * 1000)
    await open_group(page, group)
    await send_images(page, files)
    print(f"  ✓ Đã gửi {len(files)} ảnh vào nhóm {group!r}")
    if caption:
        await send_text(page, caption)
        print(f"  ✓ Đã gửi caption {caption!r}")


async def _dump_send_error(page) -> None:
    out = config.DATA_DIR
    out.mkdir(parents=True, exist_ok=True)
    try:
        await page.screenshot(path=str(out / "zalo_send_error.png"))
        (out / "zalo_send_dom.html").write_text(await page.content(), encoding="utf-8")
        print(f"  ! Lỗi. Đã lưu {out / 'zalo_send_error.png'} và {out / 'zalo_send_dom.html'}")
    except Exception:  # noqa: BLE001
        pass


async def _run(files: list[Path], caption: str | None, group: str, cdp_url: str, wait_login: int) -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        if cdp_alive(cdp_url):
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            page = next((pg for pg in ctx.pages if "zalo.me" in (pg.url or "")), None)
            own = None
            if page is None:
                page = own = await ctx.new_page()
                await page.goto(ZALO_URL, wait_until="domcontentloaded")
            print(f"Nối vào Chrome đang mở ({cdp_url}).")
            try:
                await _send_on_page(page, files, caption, group, wait_login, headless=False)
            except Exception:
                await _dump_send_error(page)
                raise
            finally:
                if own is not None:
                    await own.close()
        else:
            PROFILE.mkdir(parents=True, exist_ok=True)
            is_headless = os.environ.get("ZALO_HEADLESS") == "1"
            async with acquire_profile_lock(PROFILE):
                ctx = await p.chromium.launch_persistent_context(str(PROFILE), headless=is_headless)
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                try:
                    await page.goto(ZALO_URL, wait_until="domcontentloaded")
                    print(f"Không có Chrome CDP ở {cdp_url} -> mở Chromium riêng (profile {PROFILE}).")
                    await _send_on_page(page, files, caption, group, wait_login, headless=is_headless)
                except Exception:
                    await _dump_send_error(page)
                    raise
                finally:
                    await ctx.close()


def send(files: list[Path], caption: str | None = None, group: str = GROUP, cdp_url: str = CDP,
         wait_login: int = 180) -> None:
    missing = [str(f) for f in files if not Path(f).exists()]
    if missing:
        raise FileNotFoundError(f"Không thấy ảnh: {missing}")
    asyncio.run(_run([Path(f).resolve() for f in files], caption, group, cdp_url, wait_login))


def main() -> int:
    ap = argparse.ArgumentParser(description="Gửi ảnh phiếu test vào nhóm Zalo test")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--caption", default=None, help="vd 8412-10/12 (gửi thành tin chữ ngay sau ảnh)")
    ap.add_argument("--group", default=GROUP, help=f"tên nhóm Zalo test (mặc định {GROUP!r})")
    ap.add_argument("--cdp-url", default=CDP)
    ap.add_argument("--wait-login", type=int, default=180)
    a = ap.parse_args()
    try:
        send(a.files, a.caption, a.group, a.cdp_url, a.wait_login)
    except Exception as e:  # noqa: BLE001
        print(f"LỖI: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
