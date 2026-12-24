"""Intake pipeline: one email in, every attachment filed, parked, or accounted for.

parse -> match -> safety -> extract(+redact) -> classify -> duplicate check -> file/park -> audit.
Nothing is ever dropped silently: every attachment ends as filed, parked, duplicate, blocked
or needs_human, each with an audit entry. A failure leaves the email un-done so it is retried."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .audit import AuditLog
from .classify import classify
from .clients import Client, Match, match_client
from .config import Config
from .extract import extract
from .filing import (
    FilingError,
    build_name,
    client_dir,
    file_atomic,
    park,
    undo_run,
    verify_redacted,
)
from .mail import ParsedEmail, parse_eml
from .safety import DuplicateIndex, SafetyResult, check_email


class NoAlertRecipient(RuntimeError):
    """Unattended runs need somebody to alert. We never guess one."""


@dataclass
class AttachmentOutcome:
    filename: str
    status: str                  # filed | parked | duplicate | blocked | needs_human
    doc_type: str = ""
    flags: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    path: str = ""               # relative to the output root


@dataclass
class EmailOutcome:
    message_id: str
    status: str                  # done | blocked | needs_human | already_processed | skipped_outgoing
    client_ref: str | None = None
    match: Match | None = None
    safety: SafetyResult | None = None
    attachments: list[AttachmentOutcome] = field(default_factory=list)


def _outgoing_kind(subject: str) -> str:
    s = subject.lower()
    if "ready to sign" in s:
        return "ready_to_sign"
    if "signature needed" in s:
        return "signature_reminder"
    if "still missing documents" in s or s.startswith("reminder"):
        return "document_reminder"
    if "documents we need" in s:
        return "document_request"
    return "other"


def _clean(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:80] or "file"


class Pipeline:
    def __init__(self, root: Path, clients: list[Client], config: Config, *, run_id: str | None = None,
                 unattended: bool = False, now=None):
        if unattended and not config.alert_to:
            raise NoAlertRecipient("set alert_to in config.toml before running unattended")
        self.root, self.clients, self.config = Path(root), clients, config
        self.by_ref = {c.ref: c for c in clients}
        self.log = AuditLog(self.root / "audit" / "audit.jsonl", run_id=run_id or f"r-{uuid.uuid4().hex[:8]}", now=now)
        self.dups = DuplicateIndex()
        self._done: set[str] = set()
        for e in self.log.entries():   # rebuild memory from the log
            if e["action"] in ("email_done", "skipped_outgoing"):
                self._done.add(e["msg"])
            if e["action"] in ("filed", "parked", "duplicate") and e["detail"].get("orig_sha256"):
                self.dups.seed(e["detail"].get("dup_key", e["client"]), e["detail"]["orig_sha256"],
                               e["detail"].get("text_key", ""))

    def undo(self, run_id: str | None = None) -> int:
        return undo_run(self.root, self.log, run_id or self.log.run_id)

    # ------------------------------------------------------------------
    def process_email(self, raw: bytes) -> EmailOutcome:
        mail = parse_eml(raw, firm_address=self.config.firm_address)
        if AuditLog.msg_key(mail.message_id) in self._done:
            return EmailOutcome(mail.message_id, "already_processed")
        match = match_client(mail, self.clients)
        sent_at = mail.date.isoformat() if mail.date else None
        if mail.is_outgoing:
            self.log.write("skipped_outgoing", client=match.ref, message_id=mail.message_id,
                           detail={"kind": _outgoing_kind(mail.subject), "sent_at": sent_at})
            self._done.add(AuditLog.msg_key(mail.message_id))
            return EmailOutcome(mail.message_id, "skipped_outgoing", match.ref, match)

        safety = check_email(mail, match)
        out = EmailOutcome(mail.message_id, "blocked" if safety.block else "done", match.ref, match, safety)

        for att in mail.attachments:
            try:
                res = self._attachment(mail, att, match, safety)
            except FilingError as e:
                res = AttachmentOutcome(att.filename, "needs_human", flags=("filing_failed",), reasons=(str(e),))
                self.log.write("needs_human", client=match.ref, file=att.filename, message_id=mail.message_id,
                               detail={"reasons": [str(e)], "retry": True})
            out.attachments.append(res)

        if any(a.status == "needs_human" and "filing_failed" in a.flags for a in out.attachments):
            out.status = "needs_human"          # no email_done: it will be retried
            return out
        self.log.write("email_done", client=match.ref, message_id=mail.message_id, detail={
            "sent_at": sent_at, "match": match.method, "needs_review": match.needs_review, "flags": list(safety.flags),
            "warnings": list(safety.warnings), "route_to": safety.route_to, "blocked": safety.block,
            "pause_reminders": safety.pause_reminders,
            "attachments": {a.status: sum(x.status == a.status for x in out.attachments) for a in out.attachments}})
        self._done.add(AuditLog.msg_key(mail.message_id))
        return out

    # ------------------------------------------------------------------
    def _attachment(self, mail: ParsedEmail, att, match: Match, safety: SafetyResult) -> AttachmentOutcome:
        ref = match.ref
        if safety.block:
            self.log.write("blocked", client=ref, file=att.filename, message_id=mail.message_id,
                           detail={"flags": list(safety.flags), "reasons": ["email blocked for human review"]})
            return AttachmentOutcome(att.filename, "blocked", flags=safety.flags)

        x = extract(att)
        if not x.ok:
            self.log.write("needs_human", client=ref, file=att.filename, message_id=mail.message_id,
                           detail={"flags": list(x.flags), "reasons": [x.error]})
            return AttachmentOutcome(att.filename, "needs_human", flags=x.flags, reasons=(x.error,))

        client = self.by_ref.get(ref) if ref else None
        cls = classify(x.text, client=client, fy=self.config.fy, filename=att.filename,
                       pages=x.quality.get("pages", 1))
        flags = list(dict.fromkeys([*cls.flags, *x.flags]))
        reasons = list(cls.reasons)
        dup_key = ref if (ref and not match.needs_review) else f"?{mail.from_addr}"

        hit = self.dups.peek(dup_key, att.sha256, x.text)
        if hit:
            self.log.write("duplicate", client=ref, file=att.filename, message_id=mail.message_id,
                           detail={"kind": hit, "dup_key": dup_key, "orig_sha256": att.sha256,
                                   "text_key": DuplicateIndex.fingerprint(x.text)})
            return AttachmentOutcome(att.filename, "duplicate", cls.doc_type, ("duplicate",), (hit,))

        park_reasons: list[str] = []
        label = ref or "UNMATCHED"
        if ref is None or match.needs_review:
            park_reasons.append(match.reason or "client not confirmed")
            flags.append("client_unconfirmed")
            if ref is None and len(match.candidates) == 1:
                label = match.candidates[0]
        if client is not None and not self.config.in_scope(client.type):
            park_reasons.append(f"{client.type} clients are out of pilot scope")
            flags.append("out_of_scope")
        if flags or cls.needs_human:
            park_reasons.append("flags: " + ", ".join(flags) if flags else "type not recognised")

        ext = x.out_ext or Path(att.filename).suffix.lower()
        fp = {"orig_sha256": att.sha256, "text_key": DuplicateIndex.fingerprint(x.text), "dup_key": dup_key}
        verify = lambda b: verify_redacted(ext, b)

        if park_reasons:
            name = f"{AuditLog.msg_key(mail.message_id)[:6]}_{_clean(att.filename)}"
            if not name.lower().endswith(ext):
                name += ext
            p = park(self.root, self.config.park_dir, label, name, x.redacted_bytes, park_reasons + reasons)
            action, rel = "parked", str(p.relative_to(self.root))
            status = "parked"
        else:
            name = build_name(ref, self.config.fy, cls.doc_type, cls.issuer, ext)
            p, _st = file_atomic(client_dir(self.root, client, self.config.fy), name, x.redacted_bytes, verify=verify)
            action, rel = "filed", str(p.relative_to(self.root))
            status = "filed"
        self.dups.add(dup_key, att.sha256, x.text)
        self.log.write(action, client=ref, file=p.name, message_id=mail.message_id, detail={
            "path": rel, "doc_type": cls.doc_type, "fy_detected": cls.fy_detected, "flags": flags,
            "reasons": park_reasons + reasons, "method": x.method, "redactions": {k: v for k, v in x.findings.items() if v},
            **fp})
        return AttachmentOutcome(att.filename, status, cls.doc_type, tuple(flags), tuple(park_reasons + reasons), rel)
