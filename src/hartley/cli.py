"""Command line: process a folder of .eml files into an output folder.

  uv run python -m hartley.cli process <eml_dir> <out_dir> [--data <dataset_dir>]
  uv run python -m hartley.cli send-reminders <out_dir> [--outbox <dir>] [--today YYYY-MM-DD]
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
    a = ap.parse_args(argv)
    if a.cmd == "send-reminders":
        return _send_reminders(a)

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
