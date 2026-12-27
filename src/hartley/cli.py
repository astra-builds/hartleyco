"""Command line: process a folder of .eml files into an output folder.

  uv run python -m hartley.cli process <eml_dir> <out_dir> [--data <dataset_dir>]
  uv run python -m hartley.cli send-reminders <out_dir> [--outbox <dir>] [--today YYYY-MM-DD]
  uv run python -m hartley.cli run --source folder:<dir>|gmail [--out DIR] [--state DIR]   (every 5 min)
  uv run python -m hartley.cli health          (watchdog, every 5 min)
  uv run python -m hartley.cli daily-summary   (once a day)
  uv run python -m hartley.cli undo <run_id>   (moves that run's files to _undone/, never deletes)
Prints counts only (never client details). send-reminders sends ONLY drafts a named
person approved on the dashboard; in the pilot it writes them to a local outbox folder."""
from __future__ import annotations

import argparse
import collections
from pathlib import Path

from .clients import load_clients
from .config import load_config
from .pipeline import Pipeline


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hartley")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("process")
    pr.add_argument("eml_dir")
    pr.add_argument("out_dir")
    pr.add_argument("--data", default="Hartley_Co_Full_Dataset")
    pr.add_argument("--config", default="config.toml")
    sr = sub.add_parser("send-reminders")
    sr.add_argument("out_dir")
    sr.add_argument("--data", default="Hartley_Co_Full_Dataset")
    sr.add_argument("--config", default="config.toml")
    sr.add_argument("--outbox", default=None)
    sr.add_argument("--today", default=None)
    for name in ("run", "health", "daily-summary", "undo"):
        p = sub.add_parser(name)
        if name == "run":
            p.add_argument("--source", required=True, help="folder:<dir> or gmail")
        if name == "undo":
            p.add_argument("run_id")
        p.add_argument("--out", default="output/live")
        p.add_argument("--state", default=None)
        p.add_argument("--data", default="Hartley_Co_Full_Dataset")
        p.add_argument("--config", default="config.toml")
    a = ap.parse_args(argv)
    if a.cmd == "send-reminders":
        return _send_reminders(a)
    if a.cmd in ("run", "health", "daily-summary", "undo"):
        return _ops(a)

    pipe = Pipeline(Path(a.out_dir), load_clients(Path(a.data)), load_config(Path(a.config)))
    emails, atts = 0, collections.Counter()
    for f in sorted(Path(a.eml_dir).glob("*.eml")):
        o = pipe.process_email(f.read_bytes())
        emails += 1
        if o.status == "already_processed":
            atts["already processed"] += 1
        for x in o.attachments:
            atts[x.status] += 1
    print(f"emails: {emails}")
    for k in ("filed", "parked", "duplicate", "blocked", "needs_human", "already processed"):
        if atts[k]:
            print(f"{k.replace('_', ' ')}: {atts[k]}")
    print(f"audit log intact: {pipe.log.verify()}")
    return 0


def _ops(a) -> int:
    from datetime import UTC, datetime

    from .audit import AuditLog
    from .filing import undo_run
    from .outbox import OutboxTransport
    from .reliability import Alerter, State, check_health, daily_summary, run_once
    from .sources import FolderSource, GmailSource

    cfg = load_config(Path(a.config))
    state_dir = Path(a.state or cfg.state_dir).expanduser()
    out = Path(a.out)
    now = lambda: datetime.now(UTC)
    state = State(state_dir / "state.json")
    # Pilot: alerts land in a local outbox next to the runner state (Gmail send added with send permission).
    transport = OutboxTransport(state_dir / "alerts", from_addr=cfg.firm_address)
    alerter = Alerter(cfg.alert_to, transport, state, now=now)

    if a.cmd == "undo":
        n = undo_run(out, AuditLog(out / "audit" / "audit.jsonl", run_id="undo"), a.run_id)
        print(f"undone: {n}")
        return 0
    if not cfg.alert_to:
        print("refusing to run unattended: set alert_to in config.toml (who gets told when something fails)")
        return 1
    if a.cmd == "health":
        ok = check_health(state, alerter, now=now)
        print("healthy" if ok else "NOT healthy - alert raised")
        return 0 if ok else 3
    if a.cmd == "daily-summary":
        entries = AuditLog(out / "audit" / "audit.jsonl", run_id="summary").entries()
        subject, body = daily_summary(entries, day=now().date(), state=state.load())
        for to in cfg.alert_to:
            transport.send(to, subject, body)
        print("daily summary sent")
        return 0

    if a.source == "gmail":
        from googleapiclient.discovery import build

        from .gmail_auth import load_credentials
        source = GmailSource(build("gmail", "v1", credentials=load_credentials()))
    elif a.source.startswith("folder:"):
        source = FolderSource(Path(a.source.split(":", 1)[1]))
    else:
        print("source must be folder:<dir> or gmail")
        return 1
    clients = load_clients(Path(a.data))
    r = run_once(source, lambda: Pipeline(out, clients, cfg, unattended=True), state, alerter, now=now)
    print(f"processed: {r.processed}")
    if not r.ok:
        print(f"problem: {r.error_kind} - a person has been alerted; it will retry next run")
        return 2
    return 0


def _send_reminders(a) -> int:
    from datetime import date

    from .actions import send_approved
    from .audit import AuditLog
    from .checklist import build_view
    from .outbox import OutboxTransport
    from .reminders import plan_reminders

    out, cfg = Path(a.out_dir), load_config(Path(a.config))
    today = date.fromisoformat(a.today) if a.today else date.today()
    log = AuditLog(out / "audit" / "audit.jsonl", run_id="send-reminders")
    clients = load_clients(Path(a.data))
    view = build_view(clients, log.entries(), cfg, today=today)
    drafts = plan_reminders(view, clients, log.entries(), cfg, today=today)
    box = OutboxTransport(Path(a.outbox) if a.outbox else out / "outbox", from_addr=cfg.firm_address)
    n = send_approved(log, drafts, box, config=cfg)
    print(f"sent: {n}")
    print(f"audit log intact: {log.verify()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
