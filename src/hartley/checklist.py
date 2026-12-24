"""Per-client checklist and one-word status, derived from the audit log.

The audit log is the single source of truth. Nothing here reads Xero/XPM or the chase list
(both are stale by design); status comes only from what actually arrived and what staff did.

Status priority (one per client): needs_human > waiting_signature > missing > ready."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from .clients import Client
from .config import Config

# Checklist wording (as in client profiles) -> the document types that satisfy it.
DOC_ITEMS: dict[str, frozenset[str]] = {
    "Income statement": frozenset({"income_statement"}),
    "Bank interest statement": frozenset({"bank_interest"}),
    "Private health tax statement": frozenset({"private_health"}),
    "Car logbook summary": frozenset({"logbook"}),
    "Work-from-home hours log": frozenset({"wfh_log"}),
    "Business income summary": frozenset({"business_income"}),
    "Business expense summary": frozenset({"business_expenses"}),
    "Crypto exchange report": frozenset({"crypto"}),
    "Donation receipt": frozenset({"donations"}),
    "Rental agent EOFY statement": frozenset({"rental"}),
    "Investment loan interest statement": frozenset({"loan_interest"}),
    "Depreciation schedule": frozenset({"depreciation"}),
    "Business bank statement export": frozenset({"bank_export"}),
    "Supplier invoices (BAS)": frozenset({"supplier_invoice"}),
    "Dividend statement": frozenset({"dividends"}),
    "Share sale contract note": frozenset({"share_trades"}),
    "ETF/managed fund tax statement": frozenset({"managed_fund"}),
}

FLAG_TEXT = {
    "wrong_year": "document is for a different financial year",
    "other_person": "document is in someone else's name",
    "non_tax": "not a tax document (e.g. a personal photo)",
    "incomplete": "looks incomplete (a page or the total is missing)",
    "missing_purchase_record": "share sale has no purchase record",
    "incomplete_history": "crypto report has missing history",
    "unreadable": "photo or file is hard to read",
    "client_unconfirmed": "sender is not confirmed as this client - please confirm who it belongs to",
    "out_of_scope": "this client type is outside the pilot",
    "redaction_failed": "could not be safely cleaned of private numbers",
    "unsupported_type": "file type not supported",
    "needs_human": "needs a person to look at it",
}

_RANK = {"needs_human": 0, "waiting_signature": 1, "missing": 2, "ready": 3, "out_of_scope": 4}
OVERDUE_DAYS = 14


@dataclass(frozen=True)
class Issue:
    text: str
    key: dict          # what a staff action refers to: {"path": ...} or {"alert": ...}
    kind: str          # document | alert


@dataclass(frozen=True)
class Note:
    text: str
    count: int
    keys: tuple[dict, ...]


@dataclass(frozen=True)
class Item:
    label: str
    state: str         # received | check | missing
    file: str = ""
    note: str = ""


@dataclass
class ClientView:
    ref: str
    name: str
    type: str
    staff: str
    status: str
    items: list[Item] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    received: int = 0
    total: int = 0
    missing: list[str] = field(default_factory=list)
    other_docs: int = 0
    sent_nothing: bool = False
    last_email: date | None = None
    reminders_sent: int = 0
    pause_reminders: bool = False
    waiting_since: date | None = None
    days_waiting: int = 0
    signature_overdue: bool = False
    signature_reminders: int = 0


@dataclass
class DashboardView:
    clients: list[ClientView]
    by_ref: dict[str, ClientView]
    counts: dict[str, int]
    unassigned: list[Issue]
    today: date


def _day(iso: str | None) -> date | None:
    try:
        return datetime.fromisoformat(iso).date() if iso else None
    except ValueError:
        return None


def _shown_name(file: str) -> str:
    return re.sub(r"^[0-9a-f]{6}_", "", file or "file")


def _flag_sentence(flags: list[str]) -> str:
    return "; ".join(FLAG_TEXT.get(f, f.replace("_", " ")) for f in flags) or "type not recognised"


def build_view(clients: list[Client], entries: list[dict], config: Config, *, today: date) -> DashboardView:
    undone = {e["detail"].get("path") for e in entries if e["action"] == "undone"}
    accepted = {e["detail"].get("path") for e in entries if e["action"] == "accepted"}
    dismissed = {e["detail"].get("path") for e in entries if e["action"] == "dismissed" and e["detail"].get("path")}
    dismissed_alerts = {e["detail"].get("alert") for e in entries if e["action"] == "dismissed" and e["detail"].get("alert")}
    done_msgs = {e.get("msg") for e in entries if e["action"] == "email_done"}

    views: dict[str, ClientView] = {
        c.ref: ClientView(c.ref, c.entity, c.type, c.staff, "ready", total=len(c.required_docs)) for c in clients}
    by_client: dict[str, dict] = {c.ref: {"filed": [], "parked": [], "touched": False, "sig": None,
                                          "notes": {}, "msgs": []} for c in clients}
    unassigned: list[Issue] = []

    for e in entries:
        act, ref, d = e["action"], e.get("client"), e["detail"]
        st = by_client.get(ref) if ref else None
        path = d.get("path")

        if act in ("filed", "parked", "duplicate", "blocked", "needs_human") and st is not None:
            st["touched"] = True
        if act in ("filed", "parked") and path in undone:
            continue

        if act == "filed" and st is not None:
            st["filed"].append(e)
        elif act == "parked":
            if path in dismissed or path in accepted:
                if path in accepted and st is not None:
                    st["filed"].append(e)
                continue
            text = f"{_shown_name(e.get('file'))}: {_flag_sentence(d.get('flags', []))}"
            issue = Issue(text, {"path": path}, "document")
            if st is None:
                unassigned.append(issue)
            else:
                st["parked"].append((e, issue))
        elif act == "needs_human":
            if e.get("msg") in dismissed_alerts or (d.get("retry") and e.get("msg") in done_msgs):
                continue
            reason = (d.get("reasons") or ["could not be processed"])[0]
            issue = Issue(f"{_shown_name(e.get('file'))} could not be processed: {reason}", {"alert": e.get("msg")}, "alert")
            (unassigned if st is None else st.setdefault("alerts", [])).append(issue)
        elif act == "email_done":
            key = e.get("msg")
            if key in dismissed_alerts:
                continue
            warns = d.get("warnings") or []
            if st is not None:
                if d.get("sent_at"):
                    st["msgs"].append(_day(d["sent_at"]))
                if d.get("pause_reminders"):
                    views[ref].pause_reminders = True
            if d.get("blocked"):
                issue = Issue(" ".join(warns) or "Email blocked for review", {"alert": key}, "alert")
                (unassigned if st is None else st.setdefault("alerts", [])).append(issue)
            elif warns:
                for w in warns:
                    if st is None:
                        unassigned.append(Issue(w, {"alert": key}, "alert"))
                    else:
                        n = st["notes"].setdefault(w, [])
                        n.append({"alert": key})
        elif act == "skipped_outgoing" and st is not None:
            kind = d.get("kind")
            if kind == "document_reminder":
                views[ref].reminders_sent += 1
            elif kind == "ready_to_sign":
                st["sig"] = {"since": _day(d.get("sent_at")), "reminders": 0}
            elif kind == "signature_reminder" and st["sig"]:
                st["sig"]["reminders"] += 1
        elif act == "marked_signed" and st is not None:
            st["sig"] = None

    for c in clients:
        v, st = views[c.ref], by_client[c.ref]
        _fill_items(c, v, st)
        v.issues = [i for _, i in st["parked"]] + st.get("alerts", [])
        v.notes = [Note(t, len(k), tuple(k)) for t, k in st["notes"].items()]
        v.sent_nothing = not st["touched"]
        if v.sent_nothing:
            v.notes.insert(0, Note("Has not sent any documents yet", 1, ()))
        v.last_email = max((m for m in st["msgs"] if m), default=None)
        if st["sig"]:
            v.waiting_since = st["sig"]["since"]
            v.signature_reminders = st["sig"]["reminders"]
            if v.waiting_since:
                v.days_waiting = (today - v.waiting_since).days
                v.signature_overdue = v.days_waiting > OVERDUE_DAYS
        if not config.in_scope(c.type):
            v.status = "out_of_scope"
        elif v.issues:
            v.status = "needs_human"
        elif st["sig"]:
            v.status = "waiting_signature"
        elif v.missing:
            v.status = "missing"
        else:
            v.status = "ready"

    ordered = sorted(views.values(), key=lambda v: (_RANK[v.status], -v.days_waiting, v.ref))
    counts = {k: 0 for k in ("ready", "missing", "waiting_signature", "needs_human", "out_of_scope")}
    for v in ordered:
        counts[v.status] += 1
    return DashboardView(ordered, views, counts, unassigned, today)


def _fill_items(c: Client, v: ClientView, st: dict) -> None:
    covered: set[str] = set()
    for label in c.required_docs:
        types = DOC_ITEMS.get(label)
        if types is None:
            v.items.append(Item(label, "check", note="No rule for this item yet - a person must check it"))
            continue
        covered |= types
        got = next((e for e in st["filed"] if e["detail"].get("doc_type") in types), None)
        if got:
            v.items.append(Item(label, "received", _shown_name(got.get("file"))))
            v.received += 1
            continue
        pend = next((e for e, _ in st["parked"] if e["detail"].get("doc_type") in types), None)
        if pend:
            v.items.append(Item(label, "check", _shown_name(pend.get("file")), "received but needs a person to look at it"))
        else:
            v.items.append(Item(label, "missing"))
            v.missing.append(label)
    v.other_docs = sum(1 for e in st["filed"] if e["detail"].get("doc_type") not in covered)
