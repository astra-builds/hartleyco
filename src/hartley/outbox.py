"""Local outbox: approved reminders are written as .eml files instead of being emailed.

Used until the firm grants Gmail send permission, and as the pilot's inspectable 'sent folder'.
Same interface as any transport: send(to, subject, body)."""
from __future__ import annotations

import hashlib
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from .redact import RedactionError, contains_sensitive


class OutboxTransport:
    def __init__(self, folder: Path, *, from_addr: str):
        self.folder = Path(folder)
        self.from_addr = from_addr

    def send(self, to: str, subject: str, body: str) -> Path:
        if contains_sensitive(subject + "\n" + body):
            raise RedactionError("reminder text contains identifier-shaped text; not written")
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.from_addr, to, subject
        now = datetime.now().astimezone()
        m["Date"] = format_datetime(now)
        m["X-Hartley"] = "approved-reminder (pilot outbox, not emailed)"
        m.set_content(body)
        self.folder.mkdir(parents=True, exist_ok=True)
        name = f"{now:%Y%m%d-%H%M%S}-{hashlib.sha256((to + subject + body).encode()).hexdigest()[:8]}.eml"
        tmp = self.folder / (name + ".tmp")
        tmp.write_bytes(m.as_bytes())
        tmp.replace(self.folder / name)          # atomic: never a half-written email
        return self.folder / name
