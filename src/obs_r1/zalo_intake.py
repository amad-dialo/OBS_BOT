from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from pydantic import BaseModel, Field

from obs_r1.validator import parse_zalo_caption


class ZaloRawMessage(BaseModel):
    """Raw message scraped from the OBS Zalo group."""
    message_id: str
    sender_id: str
    sender_name: Optional[str] = None
    timestamp: datetime
    text: Optional[str] = None
    image_paths: list[str] = Field(default_factory=list)


class ZaloIntakeItem(BaseModel):
    """Normalized image unit ready for R1 VLM extraction."""
    message_id: str
    sender_id: str
    timestamp: datetime
    image_path: str
    caption: Optional[str] = None
    album_index: int = 1
    album_size: int = 1


_DEFAULT_TZ = timezone(timedelta(hours=7))


def _as_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=_DEFAULT_TZ)


def _has_valid_caption(text: Optional[str]) -> bool:
    if not text:
        return False
    return parse_zalo_caption(text).parse_success


def group_zalo_messages(
    messages: list[ZaloRawMessage],
    caption_window_seconds: int = 120,
) -> list[ZaloIntakeItem]:
    """Normalize Zalo messages into extractable image items.

    Handles:
    1. Multi-image albums in a single message (every photo inherits the album's caption).
    2. Detached captions sent in a separate text-only message shortly before or after
       a photo/album by the SAME sender (within `±caption_window_seconds`).
    """
    if not messages:
        return []

    ordered = sorted(messages, key=lambda m: _as_aware(m.timestamp))

    # Identify text-only caption messages eligible to pair with nearby captionless photos
    caption_messages: list[ZaloRawMessage] = [
        m for m in ordered if not m.image_paths and _has_valid_caption(m.text)
    ]

    items: list[ZaloIntakeItem] = []
    for msg in ordered:
        if not msg.image_paths:
            continue

        resolved_caption = msg.text.strip() if msg.text and msg.text.strip() else None

        # If photo/album has no inline caption, look for nearest valid caption from the SAME sender
        if not _has_valid_caption(resolved_caption):
            best_match: Optional[tuple[float, str]] = None
            for cap_msg in caption_messages:
                if cap_msg.sender_id != msg.sender_id:
                    continue
                delta = abs((_as_aware(msg.timestamp) - _as_aware(cap_msg.timestamp)).total_seconds())
                if delta <= caption_window_seconds and cap_msg.text:
                    if best_match is None or delta < best_match[0]:
                        best_match = (delta, cap_msg.text.strip())
            if best_match is not None:
                resolved_caption = best_match[1]

        album_size = len(msg.image_paths)
        for idx, image_path in enumerate(msg.image_paths, start=1):
            items.append(
                ZaloIntakeItem(
                    message_id=msg.message_id,
                    sender_id=msg.sender_id,
                    timestamp=msg.timestamp,
                    image_path=image_path,
                    caption=resolved_caption,
                    album_index=idx,
                    album_size=album_size,
                )
            )

    return items
