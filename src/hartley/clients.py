"""Client roster (no identifiers kept) and sender -> client matching.
Only an exact email match is automatic; everything else is a suggestion for staff."""
from __future__ import annotations

import csv
import difflib
import re
from dataclasses import dataclass
from pathlib import Path

from .mail import ParsedEmail


@dataclass(frozen=True)
class Client:
    ref: str
    entity: str
    contact_name: str
    email: str
    type: str
    profiles: tuple[str, ...]
    staff: str
    required_docs: tuple[str, ...]


@dataclass(frozen=True)
class Match:
    ref: str | None
    method: str            # email | name | subject_ref | none
    needs_review: bool
    candidates: tuple[str, ...] = ()
    reason: str = ""


_REQ = re.compile(r"Required [\d-]+ docs:\s*(.*)")


def load_clients(data_dir: Path) -> list[Client]:
    """Load the roster. TFN, Medicare, DOB and bank columns are deliberately never read."""
    data_dir = Path(data_dir)
    out = []
    with open(data_dir / "sheets/Clients.csv", newline="") as fh:
        for r in csv.DictReader(fh):
            req: tuple[str, ...] = ()
            prof = next((data_dir / "clients").glob(f"{r['client_ref']}_*/client_profile.txt"), None)
            if prof:
                m = _REQ.search(prof.read_text())
                if m:
                    req = tuple(x.strip() for x in m.group(1).split(",") if x.strip())
            out.append(Client(
                ref=r["client_ref"], entity=r["entity"], contact_name=r["contact_name"],
                email=r["email"].strip().lower(), type=r["type"],
                profiles=tuple(p.strip() for p in r["profiles"].split(",") if p.strip()),
                staff=r["staff"], required_docs=req))
    return out


def _norm(name: str) -> str:
    name = re.sub(r"\(.*?\)", " ", name.lower())
    return " ".join(re.sub(r"[^a-z ]", " ", name).split())


_REF = re.compile(r"\bC-\d{4}\b")


def match_client(mail: ParsedEmail, clients: list[Client]) -> Match:
    by_email = {c.email: c for c in clients}
    addrs = mail.to_addrs if mail.is_outgoing else [mail.from_addr]
    for a in addrs:
        if a in by_email:
            return Match(by_email[a].ref, "email", False, (by_email[a].ref,), "sender address on file")
    if mail.is_outgoing:
        return Match(None, "none", True, (), "outgoing to an address not on file")

    name = _norm(mail.from_name)
    if name:
        exact = [c.ref for c in clients if name in (_norm(c.contact_name), _norm(c.entity))]
        if len(exact) == 1:
            return Match(exact[0], "name", True, tuple(exact), "name matches but address is new - confirm")
        if len(exact) > 1:
            return Match(None, "name", True, tuple(exact), "name matches several clients - choose one")
        close = [c.ref for c in clients
                 if difflib.SequenceMatcher(None, name, _norm(c.contact_name)).ratio() >= 0.88]
        if len(close) == 1:
            return Match(close[0], "name", True, tuple(close), "similar name - confirm")

    refs = {c.ref for c in clients}
    found = [r for r in _REF.findall(mail.subject) if r in refs]
    if len(set(found)) == 1:
        return Match(found[0], "subject_ref", True, (found[0],), "client ref in subject only - confirm")
    return Match(None, "none", True, (), "unknown sender - staff to decide")
