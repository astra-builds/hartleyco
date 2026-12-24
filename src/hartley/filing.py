"""Rename and file redacted documents safely.

Atomic: write a temp file in the destination folder, verify it, then move it into place.
Nothing is ever overwritten or deleted; a failure leaves no partial file behind."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path

from .audit import AuditLog
from .clients import Client
from .redact import contains_sensitive

TYPE_LABELS = {
    "income_statement": "IncomeStatement", "bank_interest": "BankInterest", "dividends": "Dividends",
    "share_trades": "ShareTrades", "managed_fund": "ManagedFund", "crypto": "Crypto", "rental": "RentalStatement",
    "loan_interest": "LoanInterest", "depreciation": "Depreciation", "receipts": "Receipt",
    "private_health": "PrivateHealth", "donations": "Donation", "logbook": "Logbook", "wfh_log": "WFHLog",
    "business_income": "BusinessIncome", "business_expenses": "BusinessExpenses", "supplier_invoice": "SupplierInvoice", "bank_export": "BankExport",
    "other": "Other",
}


class FilingError(RuntimeError):
    """A file could not be written and verified. Nothing was left in place."""


def _safe(s: str, limit: int = 40) -> str:
    return re.sub(r"[^A-Za-z0-9-]+", "", s)[:limit] or "Unknown"


def build_name(ref: str, fy: str, doc_type: str, issuer: str, ext: str) -> str:
    ext = ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext) else ""
    return f"{_safe(ref)}_{_safe(fy)}_{TYPE_LABELS.get(doc_type, 'Other')}_{_safe(issuer)}{ext}"


def client_dir(root: Path, client: Client, fy: str) -> Path:
    folder = f"{client.ref}_{re.sub(r'[^A-Za-z0-9]+', '_', client.entity).strip('_')}"
    return Path(root) / "clients" / folder / fy


def _sha_of_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify_redacted(ext: str, data: bytes) -> bool:
    """Second line of defence at the point of writing."""
    try:
        if ext == ".csv":
            return not contains_sensitive(data.decode("utf-8", "replace"))
        if ext == ".pdf":
            import pymupdf
            with pymupdf.open(stream=data, filetype="pdf") as d:
                return not any(contains_sensitive(p.get_text()) for p in d)
    except Exception:  # noqa: BLE001
        return False
    return True


def file_atomic(dest_dir: Path, name: str, data: bytes, *,
                verify: Callable[[bytes], bool] | None = None) -> tuple[Path, str]:
    """Returns (path, 'filed' | 'already_filed'). Raises FilingError and leaves nothing behind."""
    dest_dir = Path(dest_dir)
    want = hashlib.sha256(data).hexdigest()
    stem, ext = os.path.splitext(name)
    n, final = 1, dest_dir / name
    while final.exists():
        if _sha_of_file(final) == want:
            return final, "already_filed"
        n += 1
        final = dest_dir / f"{stem}_{n}{ext}"
    tmp = dest_dir / f".tmp-{uuid.uuid4().hex}"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if _sha_of_file(tmp) != want:
            raise FilingError("read-back did not match what was written")
        if verify is not None and not verify(data):
            raise FilingError("verification of the redacted copy failed")
        os.replace(tmp, final)
    except FilingError:
        raise
    except Exception as e:
        raise FilingError(f"could not file {name}: {type(e).__name__}") from e
    finally:
        if tmp.exists():
            tmp.unlink()
    return final, "filed"


def park(root: Path, park_dir: str, label: str, name: str, data: bytes, reasons: list[str]) -> Path:
    """Put a redacted copy where a human must look at it, with the reasons beside it."""
    d = Path(root) / park_dir / _safe(label, 60)
    p, _ = file_atomic(d, name, data, verify=lambda b: verify_redacted(Path(name).suffix, b))
    file_atomic(d, p.name + ".why.txt", ("\n".join(reasons) + "\n").encode())
    return p


def undo_run(root: Path, log: AuditLog, run_id: str) -> int:
    """Move everything a run filed or parked into _undone/<run_id>/ (never deletes). Returns how many."""
    root = Path(root)
    done = {e["detail"].get("path") for e in log.entries() if e["action"] == "undone"}
    count = 0
    for e in log.entries():
        if e["run_id"] != run_id or e["action"] not in ("filed", "parked"):
            continue
        rel = e["detail"].get("path")
        if not rel or rel in done:
            continue
        for suffix in ("", ".why.txt"):
            src = root / (rel + suffix)
            if src.exists():
                dst = root / "_undone" / run_id / (rel + suffix)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
        log.write("undone", client=e["client"], file=e["file"], detail={"path": rel, "was": e["action"]})
        count += 1
    return count
