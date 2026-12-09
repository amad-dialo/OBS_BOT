"""Interactive & continuous Playwright poller for live Zalo Web (`https://chat.zalo.me/`).

Usage:
    # Single poll using saved .zalo_profile:
    python scripts/run_zalo_live.py --group "OBS Test" --headless

    # Continuous polling every 30s on saved .zalo_profile:
    python scripts/run_zalo_live.py --group "OBS Test" --headless --loop --interval-seconds 30 --extract

    # Attach directly to an already-open Chrome/Edge browser via CDP (--remote-debugging-port=9222):
    python scripts/run_zalo_live.py --group "OBS Test" --cdp-url http://127.0.0.1:9222 --loop
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from obs_r1.aggregator import PhieuAggregator
from obs_r1.extractor import PhieuVLMExtractor
from obs_r1.state_store import SQLiteStateStore
from obs_r1.zalo_intake import group_zalo_messages
from obs_r1.zalo_poller import ZaloPollerConfig, ZaloWebPoller


async def run_cycle(
    poller: ZaloWebPoller,
    store: SQLiteStateStore,
    args: argparse.Namespace,
    extractor: Optional[PhieuVLMExtractor],
    aggregator: PhieuAggregator,
    dump_dom: Path,
) -> None:
    messages = await poller.poll_once()
    intake_items = group_zalo_messages(messages)

    print(f"\nScraped {len(messages)} new message(s), {len(intake_items)} image item(s) from {args.group!r}:")
    for m in messages:
        print(
            f"  - [{m.timestamp.isoformat()}] id={m.message_id} sender={m.sender_id} "
            f"imgs={len(m.image_paths)} text={m.text!r}"
        )

    handoffs_out = []
    if extractor is not None and intake_items:
        seen_phieu = {}
        standalone = []
        for item in intake_items:
            page = extractor.process(
                item.image_path,
                zalo_caption=item.caption,
                zalo_message_id=f"{item.message_id}#{item.album_index}",
                received_at=item.timestamp,
            )
            h = aggregator.add_page(page)
            hd = h.model_dump(mode="json")
            if h.phieu_no:
                seen_phieu[h.phieu_no] = hd
            else:
                standalone.append(hd)
        handoffs_out = list(seen_phieu.values()) + standalone
        print(f"Extracted {len(handoffs_out)} phiếu handoff(s).")

    if messages or not args.out.exists():
        args.out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "group": args.group,
            "messages": [m.model_dump(mode="json") for m in messages],
            "intake_items": [i.model_dump(mode="json") for i in intake_items],
            "handoffs": handoffs_out,
        }
        args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved scraped output to {args.out}")

    if not messages and dump_dom.exists() and not args.loop:
        print(f"[Diagnostic] 0 messages matched — saved DOM diagnostic to {dump_dom}")


async def async_main(args: argparse.Namespace) -> int:
    if args.reset_seen and args.state_db.exists():
        args.state_db.unlink()

    async def on_qr(qr_path: Path) -> None:
        print(f"\n[QR LOGIN REQUIRED] Please scan the QR code in the open Chromium window (screenshot: {qr_path})")

    dump_dom = args.download_dir / "dom_diagnostic.json"
    cfg = ZaloPollerConfig(
        user_data_dir=args.profile_dir,
        download_dir=args.download_dir,
        state_db_path=args.state_db,
        group_name=args.group,
        zalo_url=args.zalo_url,
        headless=args.headless,
        cdp_url=args.cdp_url,
        auto_click_sync=args.auto_sync,
        wait_for_login_seconds=args.wait_login,
        dump_dom_path=dump_dom,
    )
    store = SQLiteStateStore(cfg.state_db_path)
    poller = ZaloWebPoller(
        config=cfg,
        state_store=store,
        on_qr_expired=on_qr,
        seen_message_ids=set() if args.reset_seen else None,
    )
    extractor = PhieuVLMExtractor() if args.extract else None
    aggregator = PhieuAggregator(state_store=store)

    target_desc = f"CDP {args.cdp_url}" if args.cdp_url else f"{args.zalo_url} (headless={args.headless})"
    print(f"Polling {target_desc} for group {args.group!r}...")

    if not args.loop:
        await run_cycle(poller, store, args, extractor, aggregator, dump_dom)
        return 0

    print(f"Continuous polling enabled (every {args.interval_seconds}s). Press Ctrl+C to stop.")
    while True:
        try:
            await run_cycle(poller, store, args, extractor, aggregator, dump_dom)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            logging.exception("Poll cycle failed (%s); retrying in %ds", exc, args.interval_seconds)
        await asyncio.sleep(args.interval_seconds)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    parser = argparse.ArgumentParser(description="Poll messages & original images from live Zalo Web.")
    parser.add_argument("--group", default="OBS Test", help="Exact Zalo group name (default: 'OBS Test')")
    parser.add_argument("--zalo-url", default="https://chat.zalo.me/", help="Zalo Web URL")
    parser.add_argument("--cdp-url", default=None, help="Attach to open Chrome/Edge CDP, e.g. http://127.0.0.1:9222")
    parser.add_argument("--auto-sync", action="store_true", help="Automatically click 'Đồng bộ ngay' if shown")
    parser.add_argument("--wait-login", type=int, default=180, help="Seconds to wait for QR scan (0 = exit immediately)")
    parser.add_argument("--headless", action="store_true", help="Run Chromium headless (default: visible window)")
    parser.add_argument("--loop", action="store_true", help="Continuously poll on an interval until Ctrl+C")
    parser.add_argument("--interval-seconds", type=int, default=30, help="Polling interval in seconds when --loop is set")
    parser.add_argument("--reset-seen", action="store_true", help="Ignore previously seen message IDs on startup")
    parser.add_argument("--extract", action="store_true", help="Also run PhieuVLMExtractor + PhieuAggregator on photos")
    parser.add_argument("--profile-dir", type=Path, default=ROOT / ".zalo_profile")
    parser.add_argument("--download-dir", type=Path, default=ROOT / "downloads" / "zalo_live")
    parser.add_argument("--state-db", type=Path, default=ROOT / "obs_r1_live_state.db")
    parser.add_argument("--out", type=Path, default=ROOT / "downloads" / "zalo_live" / "scraped.json")
    args = parser.parse_args()

    try:
        return asyncio.run(async_main(args))
    except KeyboardInterrupt:
        print("\nStopped Zalo poller.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
