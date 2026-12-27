"""Reminder drafts. Pure: reads the dashboard view + audit log, returns drafts. Sends nothing.

Ideas borrowed (adapted to clients who only use email):
- a reminder schedule that stops by itself when everything has arrived (Content Snare/TaxDome/Karbon)
- "send back with a reason": a parked document tells the client exactly what to fix (Content Snare)
- "where to find it" help next to every missing item (Content Snare help text)

Escalation continues from the firm's real history (its own earlier reminders are in the log).
After `max_reminders` reminders the draft becomes a phone-call flag, never another email.
Never gives tax advice, never asks for a TFN."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date

from .checklist import DOC_ITEMS, DashboardView, _day
from .clients import Client
from .config import Config

CADENCE_DAYS = (7, 7, 5)   # days to wait before reminder 1, 2, 3 (after the last email we sent)
ACTIVE_DAYS = 3            # client emailed us this recently: don't chase, they're working on it
SIGNATURE_DAYS = 14

HELP = {
    "Income statement": "In myGov, go to ATO > Employment > Income statements (it replaced the old payment summary; it is not a payslip).",
    "Bank interest statement": "Your bank's app or website - look for the end-of-financial-year interest summary.",
    "Private health tax statement": "Your health fund's website or app, under 'tax statement'.",
    "Car logbook summary": "Your 12-week car logbook, or a summary of total and work kilometres.",
    "Work-from-home hours log": "A diary, calendar or timesheet showing the hours you worked from home.",
    "Business income summary": "A summary of your sales or income for the year from your invoicing or accounting software.",
    "Business expense summary": "A summary of your business costs for the year from your accounting software or bank records.",
    "Crypto exchange report": "Your exchange's yearly transaction or tax report, including transfers from other wallets or exchanges.",
    "Donation receipt": "The receipt the charity emailed or gave you.",
    "Rental agent EOFY statement": "Your property manager's end-of-financial-year statement (all pages).",
    "Investment loan interest statement": "Your lender's yearly interest statement for the investment property loan.",
    "Depreciation schedule": "The report from your quantity surveyor (only needed once, or when it is updated).",
    "Business bank statement export": "A CSV or PDF export of your business bank account from your bank's website.",
    "Supplier invoices (BAS)": "Photos or PDFs of the bills you paid suppliers this quarter.",
    "Dividend statement": "Your share registry's website (e.g. the dividend or payment statement for each holding).",
    "Share sale contract note": "Your broker's sell confirmation - and the buy confirmation for the same shares.",
    "ETF/managed fund tax statement": "Your fund's annual tax (AMIT) statement, usually released in July-September.",
}

# Only problems the client can fix are ever told to the client.
CLIENT_FIX = {
    "wrong_year": "is for a different financial year - please send the one for {period}.",
    "other_person": "seems to be in someone else's name - please send the one in your own name.",
    "incomplete": "looks incomplete (a page or the total may be missing) - please send the full document.",
    "unreadable": "is hard to read - please send a clearer photo or the original PDF.",
    "missing_purchase_record": "shows a share sale - we also need the purchase record (buy confirmation) for those shares.",
    "incomplete_history": "is missing some history - please send the full report, including transfers from other exchanges.",
}

_TYPE_LABEL = {t: label for label, types in DOC_ITEMS.items() for t in types}


@dataclass(frozen=True)
class Draft:
    draft_id: str
    ref: str
    kind: str             # documents | signature | call
    level: int
    to: str | None
    subject: str
    body: str
    reasons: tuple[str, ...]


def _period(fy: str) -> str:
    start = int(fy[:4])
    return f"1 July {start} - 30 June {start + 1}"


def _history(entries: list[dict], ref: str) -> dict:
    h = {"doc_count": 0, "doc_last": None, "sig_count": 0, "sig_last": None}
    for e in entries:
        if e.get("client") != ref:
            continue
        d, act = e["detail"], e["action"]
        if act == "skipped_outgoing":
            when, kind = _day(d.get("sent_at")), d.get("kind")
            if kind in ("document_request", "document_reminder"):
                h["doc_count"] += kind == "document_reminder"
                h["doc_last"] = max(filter(None, (h["doc_last"], when)), default=None)
            elif kind in ("ready_to_sign", "signature_reminder"):
                h["sig_count"] += kind == "signature_reminder"
                h["sig_last"] = max(filter(None, (h["sig_last"], when)), default=None)
        elif act == "reminder_sent":
            when = _day(e.get("ts"))
            key = "sig" if d.get("kind") == "signature" else "doc"
            h[f"{key}_count"] += 1
            h[f"{key}_last"] = max(filter(None, (h[f"{key}_last"], when)), default=None)
        elif act == "marked_signed":
            h["sig_count"], h["sig_last"] = 0, None
    return h


def _fixes(entries: list[dict], ref: str, fy: str) -> list[str]:
    cleared = {e["detail"].get("path") for e in entries if e["action"] in ("undone", "accepted", "dismissed")}
    out = []
    for e in entries:
        if e["action"] != "parked" or e.get("client") != ref or e["detail"].get("path") in cleared:
            continue
        label = _TYPE_LABEL.get(e["detail"].get("doc_type"), "One of the files you sent")
        for f in e["detail"].get("flags", []):
            if f in CLIENT_FIX:
                line = f"- {label}: {CLIENT_FIX[f].format(period=_period(fy))}"
                if line not in out:
                    out.append(line)
    return out


def _due(last: date | None, level: int, today: date) -> bool:
    if last is None:
        return True
    return (today - last).days >= CADENCE_DAYS[min(level, len(CADENCE_DAYS)) - 1]


def _make(ref, kind, level, to, subject, body, reasons) -> Draft:
    did = hashlib.sha256(f"{ref}|{kind}|{level}|{subject}|{body}".encode()).hexdigest()[:16]
    return Draft(did, ref, kind, level, to, subject, body, tuple(reasons))


_SIGN_OFF = ("\n\nYou can simply reply to this email and attach them - photos from your phone are fine.\n"
             "Please don't email your tax file number - we don't need it.\n\nKind regards,\nHartley & Co")


def _documents_body(first: str, level: int, missing: list[str], fixes: list[str], fy: str, sent_nothing: bool) -> str:
    if level == 1:
        opening = (f"To get started on your {fy} tax return we still need:" if sent_nothing else
                   f"Thanks for what you've sent so far. To finish your {fy} tax return we still need:")
    elif level == 2:
        opening = f"Just following up on our earlier email. To finish your {fy} tax return we still need:"
    else:
        opening = (f"This is our final email reminder about your {fy} tax return. We still need:")
    if not missing:   # only replacements needed: no empty "we still need" list
        opening = {1: f"Thanks for sending your documents for your {fy} tax return.",
                   2: f"Just following up on our earlier email about your {fy} tax return.",
                   }.get(level, f"This is our final email reminder about your {fy} tax return.")
    lines = [f"Hi {first},", "", opening]
    for m in missing:
        lines.append(f"- {m}")
        if m in HELP:
            lines.append(f"  Where to find it: {HELP[m]}")
    if fixes:
        lines += ["", "Some things you sent need replacing:" if missing else
                  "We have almost everything - just some things you sent need replacing:", *fixes]
    if level >= 3:
        lines += ["", "If we don't hear from you within a week, one of our team will give you a call to help sort it out."]
    return "\n".join(lines) + _SIGN_OFF


def _signature_body(first: str, level: int, since: date | None) -> str:
    when = f" on {since.strftime('%-d %B %Y')}" if since else ""
    lines = [f"Hi {first},", "",
             f"Your tax return is ready and just needs your signature, using the signing link we sent{when}.",
             "If you can't find the link, reply to this email and we'll send it again."]
    if level >= 2:
        lines.insert(2, "Just following up - we can't lodge your return until it's signed.")
    if level >= 3:
        lines += ["", "If it's still unsigned in a week, one of our team will give you a call."]
    return "\n".join(lines) + "\n\nKind regards,\nHartley & Co"


def plan_reminders(view: DashboardView, clients: list[Client], entries: list[dict], config: Config,
                   *, today: date) -> list[Draft]:
    by_ref = {c.ref: c for c in clients}
    drafts: list[Draft] = []
    for v in view.clients:
        c = by_ref.get(v.ref)
        if c is None or v.status in ("out_of_scope", "ready") or v.pause_reminders:
            continue
        if v.last_email and (today - v.last_email).days < ACTIVE_DAYS:
            continue
        h = _history(entries, v.ref)
        first = (c.contact_name.split() or ["there"])[0]

        if v.status == "waiting_signature":
            since = h["sig_last"] or v.waiting_since
            if since and (today - since).days <= SIGNATURE_DAYS:
                continue
            level = h["sig_count"] + 1
            if h["sig_count"] >= config.max_reminders:
                drafts.append(_make(v.ref, "call", level, None, f"Phone {c.contact_name} about signing", "",
                                    [f"{h['sig_count']} signature reminders sent - phone the client"]))
                continue
            drafts.append(_make(v.ref, "signature", level, c.email,
                                ("Reminder: " if level > 1 else "") + "your tax return is ready to sign",
                                _signature_body(first, level, v.waiting_since),
                                [f"waiting for signature {v.days_waiting} days"]))
            continue

        fixes = _fixes(entries, v.ref, config.fy)
        if not v.missing and not fixes:
            continue
        level = h["doc_count"] + 1
        if h["doc_count"] >= config.max_reminders:
            drafts.append(_make(v.ref, "call", level, None, f"Phone {c.contact_name} about missing documents", "",
                                [f"{h['doc_count']} reminders sent - phone the client",
                                 "missing: " + ", ".join(v.missing)]))
            continue
        if not _due(h["doc_last"], level, today):
            continue
        prefix = {1: "", 2: "Follow-up: ", 3: "Final reminder: "}[min(level, 3)]
        drafts.append(_make(v.ref, "documents", level, c.email,
                            f"{prefix}Documents still needed for your {config.fy} tax return",
                            _documents_body(first, level, v.missing, fixes, config.fy, v.sent_nothing),
                            [f"reminder {level} of {config.max_reminders}", f"{len(v.missing)} item(s) missing",
                             *([f"{len(fixes)} item(s) to replace"] if fixes else [])]))
    return drafts


def pending(drafts: list[Draft], entries: list[dict]) -> list[Draft]:
    """Drafts nobody has approved, rejected or sent yet (what staff still need to look at)."""
    decided = {e["detail"].get("draft_id") for e in entries
               if e["action"] in ("reminder_approved", "reminder_rejected", "reminder_sent")}
    return [d for d in drafts if d.draft_id not in decided]
