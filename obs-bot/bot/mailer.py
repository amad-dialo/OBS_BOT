"""Gửi email. Bản học: ghi file .eml vào data/outbox (mở bằng Outlook/Thunderbird để xem).
Bản thật: thay _deliver() bằng smtplib (Gmail/Office365) — phần còn lại giữ nguyên.
Chống gửi trùng: outbound_emails.idempotency_key UNIQUE; key đã 'sent' thì không gửi lại."""
import mimetypes
import os
from email.message import EmailMessage
from pathlib import Path

from bot.config import OUTBOX
from bot.db import audit

FROM = os.environ.get("MAIL_FROM", "bot-ketoan@obs.example")
ACCOUNTANT = os.environ.get("OBS_ACCOUNTANT_EMAIL", "ketoan@obs.example")   # Minh chốt: cảnh báo gửi accountant


def _deliver(msg: EmailMessage, key: str) -> str:
    OUTBOX.mkdir(parents=True, exist_ok=True)
    path = OUTBOX / (key.replace(":", "_").replace("/", "_") + ".eml")
    path.write_bytes(bytes(msg))
    return str(path)


def send(cur, *, key: str, kind: str, to: str, subject: str, body: str, attachment: str | None = None,
         actor: str = "bot") -> str:
    """Trả 'sent' hoặc 'already_sent'."""
    cur.execute("""INSERT INTO outbound_emails (idempotency_key, kind, to_address, subject, attachment_path, status)
                   VALUES (%s,%s,%s,%s,%s,'approved') ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
                (key, kind, to, subject, attachment))
    row = cur.fetchone()
    if row is None:
        cur.execute("SELECT id, status FROM outbound_emails WHERE idempotency_key=%s", (key,))
        row = cur.fetchone()
        if row["status"] == "sent":
            return "already_sent"
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = FROM, to, subject
    msg.set_content(body)
    if attachment and Path(attachment).exists():
        ctype = (mimetypes.guess_type(attachment)[0] or "application/octet-stream").split("/")
        msg.add_attachment(Path(attachment).read_bytes(), maintype=ctype[0], subtype=ctype[1],
                           filename=Path(attachment).name)
    path = _deliver(msg, key)
    cur.execute("UPDATE outbound_emails SET status='sent', sent_at=now() WHERE id=%s", (row["id"],))
    audit(cur, actor, "email_sent", "outbound_emails", row["id"], {"to": to, "subject": subject, "file": path})
    return "sent"
