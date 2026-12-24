"""Command line: process a folder of .eml files into an output folder.

  uv run python -m hartley.cli process <eml_dir> <out_dir> [--data <dataset_dir>]
Prints counts only (never client details)."""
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
    a = ap.parse_args(argv)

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


if __name__ == "__main__":
    raise SystemExit(main())
