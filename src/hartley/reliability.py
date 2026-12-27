"""Keeping the intake running safely: retries, alerts, a watchdog and the daily summary.

- Each run: list the inbox, fetch and process new emails. Connection calls are retried with
  growing waits; a failure that survives the retries stops the run and alerts a person at once.
- Runner state (what was processed, open incidents, alert history) lives OUTSIDE the client-files
  folder, so an alert can still be raised when client storage is down.
- A separate watchdog alerts if no run has succeeded for 15 minutes (covers the runner dying).
- Alerts are de-duplicated across runs (one per incident, re-sent hourly while it lasts) and say
  plainly what happened and what to do. They never contain client identifiers."""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .redact import redact_text

REALERT = timedelta(minutes=60)
STALE = timedelta(minutes=15)

ALERTS = {
    "mail": ("Hartley intake: cannot reach the email inbox",
             ("The system tried several times and could not reach the email inbox.\n"
             "Client emails are safe in the inbox and will be processed automatically when the connection is back.\n"
             "Nothing was half-filed.\nIf this lasts more than an hour, check the internet connection or the Gmail sign-in.")),
    "storage": ("Hartley intake: cannot save files to the client folders",
                ("The system could not save files, so it stopped processing to make sure nothing is half-filed.\n"
                "The affected emails will be retried automatically once saving works again.\n"
                "Please check the disk or shared folder is connected and has free space.")),
    "processing": ("Hartley intake: an email could not be processed",
                   ("The system hit an unexpected problem and stopped so nothing is half-filed.\n"
                   "It will retry automatically. If this keeps happening, contact the automation partner.")),
}


def retry(fn: Callable, *, attempts: int = 3, base_delay: float = 2.0, sleep: Callable = time.sleep):
    """Call fn; on failure wait base_delay, then 2x, 4x... Raises the last error after `attempts` tries."""
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            sleep(base_delay * (2 ** i))
    raise AssertionError("unreachable")


class State:
    """Small JSON file, written atomically."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def update(self, **kw) -> dict:
        s = {**self.load(), **kw}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=1))
        os.replace(tmp, self.path)
        return s


class Alerter:
    def __init__(self, recipients, transport, state: State, *, now: Callable[[], datetime]):
        self.recipients, self.transport, self.state, self.now = tuple(recipients), transport, state, now

    def _send(self, subject: str, body: str) -> None:
        body, _ = redact_text(body)
        for to in self.recipients:
            try:
                self.transport.send(to, subject, body)
            except Exception as e:  # noqa: BLE001 - an alert must never crash the runner; keep it for later
                s = self.state.load()
                self.state.update(unsent_alerts=[*s.get("unsent_alerts", []),
                                                 {"to": to, "subject": subject, "at": self.now().isoformat(),
                                                  "error": type(e).__name__}][-50:])

    def alert(self, kind: str, subject: str, body: str) -> bool:
        s, now = self.state.load(), self.now()
        alerts = s.get("alerts", {})
        last = alerts.get(kind, {}).get("last_sent")
        if last and now - datetime.fromisoformat(last) < REALERT:
            return False
        alerts[kind] = {"since": alerts.get(kind, {}).get("since", now.isoformat()), "last_sent": now.isoformat()}
        today = [i for i in s.get("incidents_today", []) if i["at"][:10] == now.date().isoformat()]
        self.state.update(alerts=alerts, incidents_today=[*today, {"kind": kind, "at": now.isoformat()}])
        self._send(subject, body + f"\n\n(Started: {alerts[kind]['since'][:16].replace('T', ' ')} UTC)")
        return True

    def resolve(self) -> bool:
        alerts = self.state.load().get("alerts", {})
        if not alerts:
            return False
        self.state.update(alerts={})
        self._send("Hartley intake: back to normal",
                   "The problem reported earlier has cleared and the system is processing emails again.\n"
                   "Anything that was waiting has now been handled. No action needed.")
        return True


@dataclass
class RunReport:
    ok: bool
    processed: int = 0
    retry_later: int = 0
    error_kind: str | None = None


def run_once(source, make_pipeline: Callable, state: State, alerter: Alerter, *,
             now: Callable[[], datetime], sleep: Callable = time.sleep) -> RunReport:
    s = state.load()
    seen = set(s.get("seen", []))
    runs = [*s.get("runs", []), now().isoformat()][-50:]
    report = RunReport(ok=False)

    def fail(kind: str) -> RunReport:
        st = state.load()
        state.update(seen=sorted(seen), runs=runs, last_attempt=now().isoformat(), failures=st.get("failures", 0) + 1)
        alerter.alert(kind, *ALERTS[kind])
        report.error_kind = kind
        return report

    try:
        ids = retry(source.list_ids, sleep=sleep)
    except Exception:  # noqa: BLE001
        return fail("mail")
    try:
        pipe = make_pipeline()
    except OSError:
        return fail("storage")

    for mid in ids:
        if mid in seen:
            continue
        try:
            raw = retry(lambda mid=mid: source.fetch(mid), sleep=sleep)
        except Exception:  # noqa: BLE001
            return fail("mail")
        try:
            out = pipe.process_email(raw)
        except OSError:
            return fail("storage")
        except Exception:  # noqa: BLE001
            return fail("processing")
        if out.status == "needs_human" and any("filing_failed" in a.flags for a in out.attachments):
            report.retry_later += 1
            return fail("storage")          # saving is failing: stop rather than half-process the inbox
        seen.add(mid)
        report.processed += out.status != "already_processed"

    state.update(seen=sorted(seen), runs=runs, last_ok=now().isoformat(), last_attempt=now().isoformat(), failures=0)
    alerter.resolve()
    report.ok = True
    return report


def check_health(state: State, alerter: Alerter, *, now: Callable[[], datetime], max_age: timedelta = STALE) -> bool:
    last = state.load().get("last_ok")
    age = now() - datetime.fromisoformat(last) if last else None
    if age is not None and age <= max_age:
        return True
    mins = "ever" if age is None else f"{int(age.total_seconds() // 60)} minutes"
    alerter.alert("stalled", f"Hartley intake: the system has not completed a run for {mins}",
                  "The email intake has not finished a successful run recently. It may have stopped, or the\n"
                  "computer running it may be off. Client emails are safe in the inbox.\n"
                  "Please check the computer is on, or contact the automation partner.")
    return False


def daily_summary(entries: list[dict], *, day: date, state: dict) -> tuple[str, str]:
    today = [e for e in entries if e.get("ts", "")[:10] == day.isoformat()]
    c = Counter(e["action"] for e in today)
    probs = [i for i in state.get("incidents_today", []) if i["at"][:10] == day.isoformat()]
    names = {"mail": "could not reach the inbox", "storage": "could not save files",
             "processing": "an email could not be processed", "stalled": "the system stopped running for a while"}
    lines = [f"Daily summary for {day.strftime('%A %-d %B %Y')}", "",
             f"Emails processed: {c['email_done']}",
             f"Documents filed in client folders: {c['filed']}",
             f"Documents set aside for a person to check: {c['parked'] + c['needs_human']}",
             f"Repeat copies ignored: {c['duplicate']}",
             f"Suspicious emails held back: {sum(1 for e in today if e['action'] == 'email_done' and e['detail'].get('blocked'))}",
             f"Reminders approved: {c['reminder_approved']} - sent: {c['reminder_sent']}"]
    if probs:
        lines += ["", "Problems today:"] + [f"- {i['at'][11:16]} UTC: {names.get(i['kind'], i['kind'])}" for i in probs]
    else:
        lines += ["", "No problems today."]
    lines += ["", "Open the dashboard to see who is ready, who is missing what, and anything needing a person."]
    return f"Hartley intake - daily summary {day.isoformat()}", "\n".join(lines)
