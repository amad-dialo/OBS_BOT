"""Kết nối Postgres. dict_row = mỗi dòng là dict, dễ đọc hơn tuple."""
import psycopg
from psycopg.rows import dict_row

from bot.config import DATABASE_URL


def connect():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def audit(cur, actor: str, action: str, entity: str, entity_id, after=None, before=None):
    import json
    cur.execute("""INSERT INTO audit_log (actor, action, entity, entity_id, before, after)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (actor, action, entity, str(entity_id),
                 json.dumps(before, default=str) if before is not None else None,
                 json.dumps(after, default=str) if after is not None else None))
