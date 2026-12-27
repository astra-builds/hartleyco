"""Append-only, tamper-evident audit log (JSON lines, hash-chained, redacted).

Every entry is scanned for identifiers before it is written; a hit refuses the write
(fail closed). Message IDs are stored only as a short hash."""
from __future__ import annotations

import fcntl
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .redact import RedactionError, contains_sensitive

# Machine-generated hex values we produce ourselves: excluded from the identifier scan
# because random hex can contain digit runs that merely look like a TFN.
_HEX_FIELDS = {"hash", "prev", "msg", "run_id", "orig_sha256", "text_key", "sha256", "alert", "draft_id"}


def _scan_text(entry: dict) -> str:
    def strip(o):
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items() if k not in _HEX_FIELDS}
        if isinstance(o, list):
            return [strip(v) for v in o]
        return o
    return json.dumps(strip(entry), ensure_ascii=False)


def _digest(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: Path, *, run_id: str, now: Callable[[], datetime] | None = None):
        self.path = Path(path)
        self.run_id = run_id
        self._now = now or (lambda: datetime.now(UTC))
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def msg_key(message_id: str) -> str:
        return hashlib.sha256(message_id.encode()).hexdigest()[:16]

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]

    def write(self, action: str, *, client: str | None = None, file: str | None = None,
              message_id: str | None = None, detail: dict | None = None) -> dict:
        """Append one entry. A file lock makes this safe with several writers (pipeline + dashboard)."""
        with open(self.path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.seek(0)
                last = None
                for line in fh:
                    if line.strip():
                        last = json.loads(line)
                entry = {"seq": (last["seq"] + 1) if last else 1, "ts": self._now().isoformat(),
                         "run_id": self.run_id, "action": action, "client": client, "file": file,
                         "detail": detail or {}, "prev": last["hash"] if last else "0" * 64}
                if message_id is not None:
                    entry["msg"] = self.msg_key(message_id)
                if contains_sensitive(_scan_text(entry)):
                    raise RedactionError("audit entry contains identifier-shaped text; not written")
                entry["hash"] = _digest(entry)
                fh.seek(0, 2)
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                fh.flush()
                return entry
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def verify(self) -> bool:
        prev = "0" * 64
        for i, e in enumerate(self.entries(), 1):
            if e.get("seq") != i or e.get("prev") != prev or e.get("hash") != _digest(e):
                return False
            prev = e["hash"]
        return True
