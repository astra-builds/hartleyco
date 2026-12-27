"""Per-client settings. Decisions we made on the client's behalf live here as defaults,
so they can be changed per engagement without touching code.

Hard safety rules are NOT switchable from a file (see LOCKED)."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

# Rules that must hold for every client. A settings file may restate them, never relax them.
LOCKED = {"send_requires_approval": True, "modify_mailbox": False}


@dataclass(frozen=True)
class Config:
    fy: str = "2025-26"
    in_scope_types: tuple[str, ...] = ("employee", "investor", "rental", "sole_trader")
    llm_enabled: bool = False
    alert_to: tuple[str, ...] = ()
    alert_within_minutes: int = 15
    max_reminders: int = 3
    park_dir: str = "NeedsHuman"
    state_dir: str = "~/.local/state/hartley"   # runner state + alerts: kept OUTSIDE the client-files folder
    firm_address: str = "hartleyco.demo@gmail.com"
    send_requires_approval: bool = True
    modify_mailbox: bool = False

    def in_scope(self, client_type: str) -> bool:
        return client_type in self.in_scope_types

    def __post_init__(self) -> None:
        m = re.fullmatch(r"(\d{4})-(\d{2})", self.fy)
        if not m or int(m.group(2)) != (int(m.group(1)) + 1) % 100:
            raise ValueError(f"fy must look like 2025-26, got {self.fy!r}")
        if self.max_reminders < 1:
            raise ValueError("max_reminders must be at least 1")
        if self.alert_within_minutes < 1:
            raise ValueError("alert_within_minutes must be at least 1")
        for key, required in LOCKED.items():
            if getattr(self, key) != required:
                raise ValueError(f"{key} is a locked safety rule and cannot be changed")


def load_config(path: Path) -> Config:
    path = Path(path)
    if not path.exists():
        return Config()
    raw = tomllib.loads(path.read_text())
    known = {f.name for f in fields(Config)}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(unknown)}")
    for key in ("in_scope_types", "alert_to"):
        if key in raw:
            raw[key] = tuple(raw[key])
    return Config(**raw)
