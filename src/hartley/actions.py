"""The few things staff can do from the dashboard. Each one is an audited event with a name.
None of them sends anything to a client or changes any other system."""
from __future__ import annotations

from .audit import AuditLog


class ActionError(ValueError):
    pass


def _who(by: str | None) -> str:
    if not by or not by.strip():
        raise ActionError("Please say who you are first, so the action can be recorded.")
    return by.strip()


def mark_signed(log: AuditLog, ref: str, by: str | None) -> None:
    log.write("marked_signed", client=ref, detail={"by": _who(by)})


def accept_document(log: AuditLog, ref: str, path: str, by: str | None) -> None:
    log.write("accepted", client=ref, detail={"path": path, "by": _who(by)})


def dismiss(log: AuditLog, ref: str | None, key: dict, by: str | None) -> None:
    who = _who(by)
    if "path" in key:
        detail = {"path": key["path"]}
    elif "alert" in key:
        detail = {"alert": key["alert"]}
    else:
        raise ActionError("nothing to dismiss")
    log.write("dismissed", client=ref, detail={**detail, "by": who})


# ---------- reminders: approve, reject, send (the ONLY path to a client) ----------
def approve_reminder(log: AuditLog, draft, by: str | None, body: str | None = None) -> None:
    """Record a named approval of the exact text that will be sent. Staff may edit the text first."""
    who = _who(by)
    if draft.kind == "call" or not draft.to:
        raise ActionError("This is a phone-call reminder - there is no email to approve.")
    log.write("reminder_approved", client=draft.ref, detail={
        "draft_id": draft.draft_id, "kind": draft.kind, "level": draft.level, "to": draft.to,
        "subject": draft.subject, "body": body if body is not None else draft.body, "by": who})


def reject_reminder(log: AuditLog, draft, by: str | None, reason: str = "") -> None:
    log.write("reminder_rejected", client=draft.ref,
              detail={"draft_id": draft.draft_id, "reason": reason, "by": _who(by)})


def send_approved(log: AuditLog, drafts, transport, *, config) -> int:
    """Send drafts that a named person approved and nobody rejected; each at most once.
    A failure is logged and the draft stays approved, so the next run retries it."""
    if not config.send_requires_approval:          # locked in Config; belt and braces
        raise ActionError("sending without approval is not allowed")
    approved, rejected, sent = {}, set(), set()
    for e in log.entries():
        did = e["detail"].get("draft_id")
        if e["action"] == "reminder_approved":
            approved[did] = e["detail"]
        elif e["action"] == "reminder_rejected":
            rejected.add(did)
        elif e["action"] == "reminder_sent":
            sent.add(did)
    n = 0
    for d in drafts:
        a = approved.get(d.draft_id)
        if a is None or d.draft_id in rejected or d.draft_id in sent:
            continue
        try:
            transport.send(a["to"], a["subject"], a["body"])
        except Exception as exc:  # noqa: BLE001 - any transport failure is recorded, never swallowed
            log.write("reminder_send_failed", client=d.ref,
                      detail={"draft_id": d.draft_id, "error": type(exc).__name__})
            continue
        log.write("reminder_sent", client=d.ref, detail={
            "draft_id": d.draft_id, "kind": a["kind"], "level": a["level"], "by": a["by"]})
        sent.add(d.draft_id)
        n += 1
    return n
