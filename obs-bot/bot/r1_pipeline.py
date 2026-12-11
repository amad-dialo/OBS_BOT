"""R1 đầu-cuối: THƯ MỤC INBOX (ảnh phiếu + file .json mỗi tin) -> đọc phiếu -> gom trang -> bảng phieu (cho R2).

Không dùng Zalo nữa. Mỗi "tin gửi ảnh" là 1 file .json trong inbox (mặc định mock/data/inbox/):
    {"id": "m001", "sender_id": "u1", "sender_name": "Tài xế Hùng", "ts": "2026-12-10T08:00:00",
     "text": "8412-10/12", "images": ["S1_0_p1.png"]}
Ảnh nằm cùng thư mục. Tin chỉ có chữ (images rỗng) = caption gửi riêng.

Vẫn dùng CODE CỦA REPO R1 (`src/obs_r1`): group_zalo_messages (gom album + caption gửi riêng),
validate_and_triage, PhieuAggregator. Chạy lại bao nhiêu lần cũng được: ảnh đã đọc bị bỏ qua (theo id tin + hash ảnh).

Chạy:  python -m bot.r1_pipeline            (EXTRACTOR=mock: dùng đáp án; EXTRACTOR=r1: gọi LLM thật)
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from bot import config
from bot.db import audit, connect

load_dotenv(config.ROOT.parent / ".env")
load_dotenv(config.ROOT / ".env")

sys.path.insert(0, config.R1_SRC)
from obs_r1.aggregator import PhieuAggregator  # noqa: E402
from obs_r1.schemas import DocumentType, PhieuExtractionRaw, R1PageResult, R1Status, SealStatus  # noqa: E402
from obs_r1.validator import validate_and_triage  # noqa: E402
from obs_r1.zalo_intake import ZaloRawMessage, group_zalo_messages  # noqa: E402

sys.path.insert(0, str(config.ROOT / "adapter"))
from r1_adapter import Assembled, _upsert, parse_qty  # noqa: E402

ACTOR = "bot:R1"
TRUTH = config.ROOT / "mock" / "data" / "truth"


def read_inbox(inbox: Path) -> list[ZaloRawMessage]:
    """Đọc mọi file .json trong inbox. File hỏng / ảnh thiếu -> bỏ qua và in cảnh báo (không làm hỏng cả lượt)."""
    msgs = []
    for f in sorted(inbox.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            imgs = [str((inbox / n).resolve()) for n in d.get("images") or []]
            missing = [i for i in imgs if not Path(i).exists()]
            if missing:
                print(f"  ! {f.name}: thiếu ảnh {missing} -> bỏ qua, lượt sau thử lại")
                continue
            msgs.append(ZaloRawMessage(message_id=d["id"], sender_id=d["sender_id"], sender_name=d.get("sender_name"),
                                       timestamp=datetime.fromisoformat(d["ts"]), text=d.get("text"),
                                       image_paths=imgs))
        except Exception as e:  # noqa: BLE001
            print(f"  ! {f.name}: không đọc được ({e}) -> bỏ qua")
    return msgs


def truth_file(image_path: str) -> Path:
    """Đáp án mock theo tên ảnh; nếu ảnh bị đổi tên thì tìm theo hash."""
    by_name = TRUTH / f"{Path(image_path).name}.json"
    if by_name.exists():
        return by_name
    sha = hashlib.sha256(Path(image_path).read_bytes()).hexdigest()
    idx = json.loads((TRUTH / "index.json").read_text(encoding="utf-8"))
    return TRUTH / f"{idx[sha]}.json"


def extract(item) -> R1PageResult:
    mid = f"{item.message_id}#{item.album_index}"
    if config.EXTRACTOR == "mock":
        try:
            raw = PhieuExtractionRaw.model_validate_json(truth_file(item.image_path).read_text(encoding="utf-8"))
            return validate_and_triage(raw=raw, source_file=item.image_path, provider="mock", model="truth-json",
                                       zalo_caption=item.caption, zalo_message_id=mid, received_at=item.timestamp)
        except (KeyError, FileNotFoundError):
            pass
    from obs_r1.extractor import PhieuVLMExtractor

    return PhieuVLMExtractor().process(item.image_path, item.caption, zalo_message_id=mid, received_at=item.timestamp)


def page_status(p: R1PageResult) -> str:
    if p.status == R1Status.REJECTED:
        return "ignored"
    if p.raw.document_type == DocumentType.OTHER_DOCUMENT or not p.raw.so_phieu:
        return "review"
    return "pending"


def save_page(cur, item, page: R1PageResult) -> int | None:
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


def upgrade_mock_to_live(cur, existing: dict, it, msg_key: str) -> None:
    """Gắn bản ghi ảnh mock vào tin Zalo thật + chấm lại R1 theo caption/giờ mới, để sync_phieu dựng lại phiếu."""
    cur.execute("""UPDATE zalo_messages SET zalo_msg_id=%s, posted_at=%s, sender=%s, caption=%s, image_path=%s
                   WHERE id=%s""",
                (msg_key, it.timestamp, it.sender_id, it.caption, it.image_path, existing["id"]))
    cur.execute("SELECT id, result FROM r1_pages WHERE zalo_message_id=%s", (existing["id"],))
    row = cur.fetchone()
    if row:
        old = R1PageResult.model_validate(row["result"])
        new = validate_and_triage(raw=old.raw, source_file=it.image_path, provider=old.provider, model=old.model,
                                  zalo_caption=it.caption, zalo_message_id=msg_key, received_at=it.timestamp)
        st = page_status(new)
        cur.execute("""UPDATE r1_pages SET triage=%s, status=%s, result=%s WHERE id=%s""",
                    (new.status.value, st, new.model_dump_json(), row["id"]))
        # Các trang khác của cùng phiếu cũng phải dựng lại -> đưa về 'pending'
        if new.raw.so_phieu:
            cur.execute("UPDATE r1_pages SET status='pending' WHERE so_phieu=%s AND status='assembled'",
                        (new.raw.so_phieu,))
    audit(cur, ACTOR, "zalo_live_upgraded_mock", "zalo_messages", existing["id"],
          {"new_zalo_msg_id": msg_key, "old_zalo_msg_id": existing["zalo_msg_id"], "caption": it.caption})


def run() -> dict:
    inbox = config.INBOX
    if not inbox.exists():
        print(f"Inbox chưa có: {inbox} (chạy python mock/generate.py hoặc tạo đơn test ở /mock/new)")
        return {"messages": 0, "images": 0, "phieu": []}
    msgs = read_inbox(inbox)
    # Gom TẤT CẢ tin mỗi lượt (để caption gửi riêng vẫn ghép được), rồi chỉ đọc ảnh chưa có trong DB
    items = group_zalo_messages(msgs)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, zalo_msg_id, image_sha256 FROM zalo_messages")
        rows = cur.fetchall()
        seen_ids = {r["zalo_msg_id"] for r in rows}
        sha_to_row = {r["image_sha256"]: r for r in rows}
        n_new = n_dup = 0
        for it in items:
            msg_key = f"{it.message_id}#{it.album_index}"
            if msg_key in seen_ids:
                continue
            sha = hashlib.sha256(Path(it.image_path).read_bytes()).hexdigest()
            existing = sha_to_row.get(sha)
            if existing is not None:
                is_live = it.message_id.startswith("bb_msg_id_")
                existing_is_live = (existing["zalo_msg_id"] or "").startswith("bb_msg_id_")
                if is_live and not existing_is_live:
                    # Ảnh y hệt (cùng hash) đã vào qua inbox mock, giờ về từ Zalo thật: gắn bản ghi cũ vào tin Zalo,
                    # rồi CHẤM LẠI R1 với caption/giờ của tin Zalo (nội dung ảnh giống hệt nên không cần đọc lại ảnh).
                    upgrade_mock_to_live(cur, existing, it, msg_key)
                    seen_ids.add(msg_key)
                    existing["zalo_msg_id"] = msg_key
                    n_new += 1
                    print(f"  {msg_key:8} {Path(it.image_path).name:16} -> gắn vào ảnh mock zalo_messages#{existing['id']}, chấm lại R1")
                    continue
                if is_live:
                    cur.execute(
                        """SELECT 1 FROM audit_log
                           WHERE actor=%s AND action='zalo_duplicate_image_skipped'
                             AND after->>'incoming_msg_id'=%s LIMIT 1""",
                        (ACTOR, msg_key),
                    )
                    if not cur.fetchone():
                        audit(cur, ACTOR, "zalo_duplicate_image_skipped", "zalo_messages", existing["id"],
                              {"incoming_msg_id": msg_key, "existing_zalo_msg_id": existing["zalo_msg_id"],
                               "sha256": sha[:12]})
                n_dup += 1  # cùng 1 ảnh gửi lại -> không đọc lại, không tốn API
                continue
            page = extract(it)
            if save_page(cur, it, page):
                seen_ids.add(msg_key)
                cur.execute("SELECT id FROM zalo_messages WHERE image_sha256=%s", (sha,))
                sha_to_row[sha] = {"id": cur.fetchone()["id"], "zalo_msg_id": msg_key, "image_sha256": sha}
                n_new += 1
                print(f"  {page.zalo_message_id:8} {Path(it.image_path).name:16} caption={it.caption!s:12} -> {page.status.value}")
        audit(cur, ACTOR, "inbox_scan", "inbox", None, {"messages": len(msgs), "images": n_new, "dup_images": n_dup})
        log = sync_phieu(cur)
    print(f"Inbox {inbox}: {len(msgs)} tin, {n_new} ảnh mới" + (f", {n_dup} ảnh trùng bỏ qua" if n_dup else ""))
    for l in log:
        print("  phiếu", json.dumps(l, ensure_ascii=False))
    return {"messages": len(msgs), "images": n_new, "phieu": log}


if __name__ == "__main__":
    run()
