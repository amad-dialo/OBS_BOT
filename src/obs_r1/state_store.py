from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from obs_r1.schemas import R1PageResult


class SQLiteStateStore:
    """Durable SQLite persistence for Zalo dedup state and multi-page Phiếu assembly."""

    def __init__(self, db_path: str | Path = "obs_r1_state.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS seen_messages (
                    message_id   TEXT PRIMARY KEY,
                    sender_id    TEXT,
                    sent_at      TEXT,
                    processed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS phieu_pages (
                    phieu_no     TEXT NOT NULL,
                    page_number  INTEGER NOT NULL,
                    revision     INTEGER NOT NULL DEFAULT 1,
                    page_json    TEXT NOT NULL,
                    updated_at   TEXT NOT NULL,
                    PRIMARY KEY (phieu_no, page_number)
                );

                CREATE TABLE IF NOT EXISTS phieu_revisions (
                    phieu_no     TEXT PRIMARY KEY,
                    revision     INTEGER NOT NULL DEFAULT 1,
                    updated_at   TEXT NOT NULL
                );
                """
            )

    def has_seen(self, message_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM seen_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            return row is not None

    def mark_seen(
        self,
        message_id: str,
        sender_id: Optional[str] = None,
        sent_at: Optional[datetime] = None,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        sent_iso = sent_at.isoformat() if sent_at else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO seen_messages (message_id, sender_id, sent_at, processed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(message_id) DO NOTHING
                """,
                (message_id, sender_id, sent_iso, now_iso),
            )

    def load_seen_ids(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT message_id FROM seen_messages").fetchall()
            return {row["message_id"] for row in rows}

    def save_page(
        self,
        phieu_no: str,
        page_number: int,
        revision: int,
        page: R1PageResult,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        page_json = page.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO phieu_pages (phieu_no, page_number, revision, page_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(phieu_no, page_number) DO UPDATE SET
                    revision = excluded.revision,
                    page_json = excluded.page_json,
                    updated_at = excluded.updated_at
                """,
                (phieu_no, page_number, revision, page_json, now_iso),
            )
            conn.execute(
                """
                INSERT INTO phieu_revisions (phieu_no, revision, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(phieu_no) DO UPDATE SET
                    revision = excluded.revision,
                    updated_at = excluded.updated_at
                """,
                (phieu_no, revision, now_iso),
            )

    def get_revision(self, phieu_no: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT revision FROM phieu_revisions WHERE phieu_no = ?",
                (phieu_no,),
            ).fetchone()
            return int(row["revision"]) if row else 1

    def load_all_pages(self) -> dict[str, tuple[int, dict[int, R1PageResult]]]:
        """Return `{phieu_no: (revision, {page_number: R1PageResult})}` from SQLite."""
        result: dict[str, tuple[int, dict[int, R1PageResult]]] = {}
        with self._connect() as conn:
            rev_rows = conn.execute("SELECT phieu_no, revision FROM phieu_revisions").fetchall()
            revs = {r["phieu_no"]: int(r["revision"]) for r in rev_rows}

            page_rows = conn.execute(
                "SELECT phieu_no, page_number, revision, page_json FROM phieu_pages ORDER BY phieu_no, page_number"
            ).fetchall()
            for row in page_rows:
                phieu_no = row["phieu_no"]
                page_num = int(row["page_number"])
                page = R1PageResult.model_validate_json(row["page_json"])
                if phieu_no not in result:
                    result[phieu_no] = (revs.get(phieu_no, int(row["revision"])), {})
                result[phieu_no][1][page_num] = page
        return result
