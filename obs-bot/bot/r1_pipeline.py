"""R1 đầu-cuối: Zalo Web -> ảnh + caption -> đọc phiếu -> gom trang -> bảng phieu (cho R2).

Dùng trực tiếp CODE CỦA REPO R1 (`src/obs_r1`): ZaloWebPoller, group_zalo_messages,
validate_and_triage, PhieuAggregator, SQLiteStateStore.

Chạy:  python -m bot.r1_pipeline            (EXTRACTOR=mock: dùng đáp án; EXTRACTOR=r1: gọi LLM thật)
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from bot import config, mailer
from bot.db import audit, connect

sys.path.insert(0, config.R1_SRC)
from obs_r1.aggregator import PhieuAggregator  # noqa: E402
from obs_r1.schemas import DocumentType, PhieuExtractionRaw, R1PageResult, R1Status, SealStatus  # noqa: E402
from obs_r1.state_store import SQLiteStateStore  # noqa: E402
from obs_r1.validator import validate_and_triage  # noqa: E402
from obs_r1.zalo_intake import group_zalo_messages  # noqa: E402
from obs_r1.zalo_poller import ZaloPollerConfig, ZaloWebPoller  # noqa: E402

sys.path.insert(0, str(config.ROOT / "adapter"))
from r1_adapter import Assembled, _upsert, parse_qty  # noqa: E402

ACTOR = "bot:R1"
TRUTH = config.ROOT / "mock" / "data" / "truth"


def extract(item, src_name: str | None) -> R1PageResult:
    if config.EXTRACTOR == "mock":
        stem = Path(src_name).stem if src_name else Path(item.image_path).stem
        raw = PhieuExtractionRaw.model_validate_json((TRUTH / f"{stem}.json").read_text(encoding="utf-8"))
        return validate_and_triage(
            raw=raw,
            source_file=item.image_path,
            provider="mock",
            model="truth-json",
            zalo_caption=item.caption,
            zalo_message_id=f"{item.message_id}#{item.album_index}",
            received_at=item.timestamp,
        )
    from obs_r1.extractor import PhieuVLMExtractor

    return PhieuVLMExtractor().process(
        item.image_path,
        item.caption,
        zalo_message_id=f"{item.message_id}#{item.album_index}",
        received_at=item.timestamp,
    )


def page_status(p: R1PageResult) -> str:
    if p.status == R1Status.REJECTED:
        return "ignored"
    if p.raw.document_type == DocumentType.OTHER_DOCUMENT or not p.raw.so_phieu:
        return "review"
    return "pending"


def save_page(cur, item, page: R1PageResult) -> int | None:
    import hashlib

    sha = hashlib.sha256(Path(item.image_path).read_bytes()).hexdigest()
    cur.execute(
        """INSERT INTO zalo_messages (zalo_msg_id, posted_at, sender, caption, image_path, image_sha256)
           VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
        (page.zalo_message_id, item.timestamp, item.sender_id, item.caption, item.image_path, sha),
    )
    row = cur.fetchone()
    if not row:
        return None
    cur.execute(
        """INSERT INTO r1_pages (zalo_message_id, so_phieu, page_number, total_pages, triage, status, result)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (
            row["id"],
            page.raw.so_phieu,
            page.raw.page_number,
            page.raw.total_pages,
            page.status.value,
            page_status(page),
            page.model_dump_json(),
        ),
    )
    return cur.fetchone()["id"]


def sync_phieu(cur) -> list[dict]:
    """Dựng lại PhieuAggregator từ DB cho từng số phiếu có trang mới, rồi ghi bảng phieu."""
    cur.execute("SELECT DISTINCT so_phieu FROM r1_pages WHERE status='pending'")
    log = []
    for so in [r["so_phieu"] for r in cur.fetchall()]:
        cur.execute(
            """SELECT r.id, r.zalo_message_id, r.result FROM r1_pages r
               WHERE so_phieu=%s AND status IN ('pending','assembled','superseded')
               ORDER BY (result->>'received_at'), id""",
            (so,),
        )
        rows = cur.fetchall()
        agg = PhieuAggregator()
        pages = {}
        for r in rows:
            p = R1PageResult.model_validate(r["result"])
            pages[p.source_file] = (r, p)
            agg.add_page(p)
        h = agg.get(so)
        if h is None or h.missing_pages:
            missing = h.missing_pages if h else []
            log.append({"phieu": so, "result": f"PENDING_PAGES thiếu trang {missing}"})
            continue

        chosen = [pages[f] for f in h.page_files]
        reasons = [c.value for c in h.review_reasons]
        lines = []
        for li in h.lines:  # chốt chặn: tự đọc lại số lượng
            mine = parse_qty(li.qty_raw)
            if mine is not None and li.qty_received is not None and Decimal(str(li.qty_received)) != mine:
                reasons.append(f"QTY_PARSE_DISAGREE {li.item_code} raw={li.qty_raw!r}")
            lines.append(
                {
                    "item_code": li.item_code,
                    "item_text": li.item_text,
                    "unit": li.unit,
                    "qty_raw": li.qty_raw,
                    "qty_received": str(li.qty_received) if li.qty_received is not None else None,
                }
            )
        last_row = chosen[-1][0]
        a = Assembled(
            phieu_no=so,
            store_code=h.store_code,
            delivery_date=str(h.delivery_date) if h.delivery_date else None,
            delivery_note=h.delivery_note,
            supplier=h.supplier,
            has_seal=h.has_seal and h.seal_status != SealStatus.MISSING_SEAL,
            seal_has_signature=h.seal_has_signature,
            seal_po_no=h.seal_po_no,
            seal_date=str(h.seal_date) if h.seal_date else None,
            caption_store_code=h.caption_store_code,
            caption_date=str(h.caption_date) if h.caption_date else None,
            review_reasons=reasons,
            lines=lines,
            po_numbers=list(h.po_numbers),
            zalo_message_id=last_row["zalo_message_id"],
            chosen_page_ids=[r["id"] for r, _ in chosen],
            superseded_page_ids=[r["id"] for r in rows if r["id"] not in {c["id"] for c, _ in chosen}],
            extraction={
                "po_numbers": list(h.po_numbers),
                "r1_status": h.status.value,
                "model": f"{chosen[0][1].provider}:{chosen[0][1].model}",
                "revision": h.revision,
                "raw_extraction": h.extraction,
                "handoff": json.loads(h.model_dump_json()),
            },
        )
        result = _upsert(cur, a)
        cur.execute("UPDATE r1_pages SET status='assembled' WHERE id = ANY(%s)", (a.chosen_page_ids,))
        if a.superseded_page_ids:
            cur.execute("UPDATE r1_pages SET status='superseded' WHERE id = ANY(%s)", (a.superseded_page_ids,))
        log.append({"phieu": so, "r1_status": h.status.value, "result": result, "reasons": reasons})
    return log


def run() -> dict:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT zalo_msg_id FROM zalo_messages WHERE zalo_msg_id IS NOT NULL")
        seen = {r["zalo_msg_id"].split("#")[0] for r in cur.fetchall()}
    qr_alert = {}

    async def on_qr(path):
        qr_alert["path"] = str(path)

    cfg = ZaloPollerConfig(
        user_data_dir=config.DATA_DIR / "zalo_profile",
        download_dir=config.DATA_DIR / "zalo",
        state_db_path=config.DATA_DIR / "r1_state.db",
        zalo_url=config.ZALO_URL,
        headless=config.HEADLESS,
    )
    poller = ZaloWebPoller(
        cfg,
        state_store=SQLiteStateStore(cfg.state_db_path),
        on_qr_expired=on_qr,
        seen_message_ids=seen,
    )
    msgs = asyncio.run(poller.poll_once())

    with connect() as conn, conn.cursor() as cur:
        if qr_alert:
            today = datetime.now().strftime("%Y%m%d")
            mailer.send(
                cur,
                key=f"zalo_qr:{today}",
                kind="alert",
                to=mailer.ACCOUNTANT,
                subject="[OBS bot] Zalo Web cần quét lại mã QR",
                body="Phiên Zalo Web đã hết hạn. Mở máy chạy bot và quét lại QR (ảnh đính kèm).",
                attachment=qr_alert["path"],
                actor=ACTOR,
            )
            print("Zalo: cần quét lại QR -> đã báo kế toán")
            return {"qr_required": True}

        items = group_zalo_messages(msgs)
        n_new = 0
        for it in items:
            src_name = poller.image_source_names.get(it.image_path)
            page = extract(it, src_name)
            if save_page(cur, it, page):
                n_new += 1
                print(f"  {page.zalo_message_id:8} caption={it.caption!s:12} -> {page.status.value}")
        audit(cur, ACTOR, "zalo_poll", "zalo", None, {"messages": len(msgs), "images": n_new})
        log = sync_phieu(cur)
    for l in log:
        print("  phiếu", json.dumps(l, ensure_ascii=False))
    return {"messages": len(msgs), "images": n_new, "phieu": log}


if __name__ == "__main__":
    run()
