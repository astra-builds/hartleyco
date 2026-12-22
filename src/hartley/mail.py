"""Parse a raw email into a ParsedEmail. Text fields are redacted at parse time;
attachment bytes stay in memory only and are never shown in repr."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

from .redact import redact_text


@dataclass(frozen=True)
class Attachment:
    filename: str           # redacted
    content_type: str
    sha256: str
    size: int
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class ParsedEmail:
    message_id: str
    from_addr: str
    from_name: str
    to_addrs: list[str]
    subject: str            # redacted
    date: datetime | None
    body: str               # redacted
    body_findings: Counter  # identifier counts in subject+body (no values)
    attachments: list[Attachment]
    is_outgoing: bool


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, d):
        self.parts.append(d)

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "div", "li", "tr"):
            self.parts.append("\n")


def _html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    return re.sub(r"[ \t]+", " ", "".join(p.parts)).strip()


def _attachments(msg: EmailMessage) -> list[Attachment]:
    out = []
    for part in msg.iter_attachments():
        if part.get_content_type() == "message/rfc822":
            out.extend(_attachments(part.get_content()))
            continue
        data = part.get_payload(decode=True) or b""
        name, _ = redact_text(part.get_filename() or "unnamed")
        out.append(Attachment(name, part.get_content_type(), hashlib.sha256(data).hexdigest(), len(data), data))
    return out


def parse_eml(raw: bytes, *, firm_address: str) -> ParsedEmail:
    msg: EmailMessage = BytesParser(policy=policy.default).parsebytes(raw)
    from_name, from_addr = parseaddr(str(msg.get("From", "")))
    to_addrs = [a.lower() for _, a in getaddresses([str(msg.get(h, "")) for h in ("To", "Cc")]) if a]
    try:
        date = parsedate_to_datetime(str(msg["Date"])) if msg["Date"] else None
    except (TypeError, ValueError):
        date = None

    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = ""
    if body_part is not None:
        body = body_part.get_content()
        if body_part.get_content_type() == "text/html":
            body = _html_to_text(body)
    body, f1 = redact_text(body)
    subject, f2 = redact_text(str(msg.get("Subject", "")))

    mid = str(msg.get("Message-ID", "")).strip() or f"<sha256-{hashlib.sha256(raw).hexdigest()[:32]}@local>"
    return ParsedEmail(
        message_id=mid, from_addr=from_addr.lower(), from_name=from_name.strip(), to_addrs=to_addrs,
        subject=subject, date=date, body=body, body_findings=f1 + f2 + Counter({k: 0 for k in f1}),
        attachments=_attachments(msg), is_outgoing=from_addr.lower() == firm_address.lower(),
    )
