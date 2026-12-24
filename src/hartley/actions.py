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
