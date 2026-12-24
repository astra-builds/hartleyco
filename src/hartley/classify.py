"""Rules-based document classifier on REDACTED text.

Decides document type, issuer (for the file name), financial year, and flags
for humans. Deterministic and explainable: every decision carries a reason.
No AI here; an optional LLM fallback for 'other' can be added once approved.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from .clients import Client

# (type, pattern) - first match wins, so order matters.
RULES: list[tuple[str, re.Pattern[str]]] = [(t, re.compile(p, re.IGNORECASE | re.MULTILINE)) for t, p in [
    ("private_health", r"private health insurance (tax )?statement"),
    ("income_statement", r"income statement|payment summary"),
    ("loan_interest", r"interest charged|loan purpose|borrower:"),
    ("bank_interest", r"interest (summary|earned)"),
    ("dividends", r"dividend statement|franking credit|franked amount"),
    ("share_trades", r"contract note|(sell|buy) confirmation|units (sold|bought)"),
    ("managed_fund", r"\bAMIT\b|annual tax statement|managed fund|distribution statement"),
    ("crypto", r"crypto|coin exchange|wallet|disposals \(aud\)"),
    ("depreciation", r"depreciation schedule|division 4[03]\b"),
    ("rental", r"rent received|rental statement"),
    ("donations", r"donation|\bDGR\b|tax deductible receipt"),
    ("logbook", r"log ?book"),
    ("wfh_log", r"\bWFH\b|work(ing)? from home"),
    ("business_expenses", r"expenses? summary|total expenses"),
    ("business_income", r"(income|sales) summary|total sales"),
    ("bank_export", r"\A\s*date\s*,.*amount"),
    ("supplier_invoice", r"\binv\s?\d+|tax invoice|supplies\b"),
    ("receipts", r"receipt|\btotal\b"),
]]

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}
_PERIOD = re.compile(r"1 July (\d{4})\s*[-–]\s*30 June (\d{4})", re.IGNORECASE)
_FY_TOKEN = re.compile(r"(?<!\d)(20\d{2})[-/](\d{2})(?![-/]?\d)")
_DATE_WORDS = re.compile(r"(?<!\d)(\d{1,2}) (" + "|".join(_MONTHS) + r") (20\d{2})", re.IGNORECASE)
_DATE_DMY = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(20\d{2})")
_DATE_ISO = re.compile(r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)")
_NAME = re.compile(r"^\s*(Employee|Account holder|Member|Donor|Driver|Investor|Shareholder|Customer|"
                   r"Owner|Borrower|Account)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_PAGES = re.compile(r"page \d+ of (\d+)", re.IGNORECASE)
_WATERMARK = re.compile(r"sample|test data|fictional organisation|^\W*$|^(\w ){2,}", re.IGNORECASE)
_MONEY = re.compile(r"\$\s?\d")


@dataclass(frozen=True)
class Classification:
    doc_type: str
    issuer: str
    fy_detected: str | None
    flags: tuple[str, ...]
    needs_human: bool
    name_on_doc: str | None
    reasons: tuple[str, ...]


def fy_of_date(d: date) -> str:
    start = d.year if d.month >= 7 else d.year - 1
    return f"{start}-{str(start + 1)[2:]}"


def _detect_fy(text: str) -> tuple[str | None, str]:
    if m := _PERIOD.search(text):
        return f"{m.group(1)}-{m.group(2)[2:]}", "period stated on document"
    for m in _FY_TOKEN.finditer(text):
        if int(m.group(2)) == (int(m.group(1)) + 1) % 100:
            return f"{m.group(1)}-{m.group(2)}", "financial year stated on document"
    fys: list[str] = []
    for d_, mon, y in _DATE_WORDS.findall(text):
        fys.append(_safe_fy(int(y), _MONTHS[mon.lower()], int(d_)))
    for d_, mon, y in _DATE_DMY.findall(text):
        fys.append(_safe_fy(int(y), int(mon), int(d_)))
    for y, mon, d_ in _DATE_ISO.findall(text):
        fys.append(_safe_fy(int(y), int(mon), int(d_)))
    fys = [f for f in fys if f]
    if fys:
        return max(set(fys), key=fys.count), "dates on document"
    return None, "no date found"


def _safe_fy(y: int, m: int, d: int) -> str | None:
    try:
        return fy_of_date(date(y, m, d))
    except ValueError:
        return None


def _issuer(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    pick = None
    for i, ln in enumerate(lines):
        if ln.lower().startswith("fictional organisation") and i > 0:
            pick = lines[i - 1]
            break
    if pick is None:
        pick = next((ln for ln in lines if not _WATERMARK.search(ln)), "")
    pick = re.sub(r"[（(].*", "", pick)
    words = re.findall(r"[A-Za-z0-9]+", pick)
    return "".join(w[:1].upper() + w[1:].lower() if w.isupper() else w[:1].upper() + w[1:] for w in words)[:30] or "Unknown"


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", "", s.lower().replace("-", " ")).split())


def classify(text: str, *, client: Client | None, fy: str, filename: str = "", pages: int = 1) -> Classification:
    flags: list[str] = []
    reasons: list[str] = []

    doc_type = "other"
    for t, pat in RULES:
        if m := pat.search(text):
            doc_type = t
            reasons.append(f"type: found '{m.group(0).strip()}'")
            break
    if doc_type == "other" and _MONEY.search(text) and (_DATE_DMY.search(text) or _DATE_WORDS.search(text)) \
            and len(text.splitlines()) <= 15:
        doc_type = "receipts"
        reasons.append("type: short document with a date and an amount - looks like a receipt")
    if doc_type == "other":
        if not _MONEY.search(text):
            flags.append("non_tax")
            reasons.append("no amounts or tax wording - looks like non-tax content")
        else:
            reasons.append("type not recognised")

    fy_found, why = _detect_fy(text)
    reasons.append(f"year: {fy_found or 'unknown'} ({why})")
    if fy_found and fy_found != fy:
        flags.append("wrong_year")

    name_on_doc = None
    if (m := _NAME.search(text)) and client is not None:
        name_on_doc = m.group(2)
        if _norm(name_on_doc) not in {_norm(client.contact_name), _norm(client.entity)}:
            flags.append("other_person")
            reasons.append("name on document is not this client")

    if (m := _PAGES.search(text)) and int(m.group(1)) > pages:
        flags.append("incomplete")
        reasons.append(f"says {m.group(1)} pages, only {pages} received")
    if doc_type == "share_trades" and re.search(r"purchase .*not included", text, re.IGNORECASE):
        flags.append("missing_purchase_record")
    if doc_type == "crypto" and re.search(r"not shown|missing", text, re.IGNORECASE):
        flags.append("incomplete_history")
    if doc_type == "receipts" and not re.search(r"\btotal\b", text, re.IGNORECASE):
        flags.append("incomplete")
        reasons.append("receipt has no total - may be cut off")

    return Classification(doc_type, _issuer(text), fy_found, tuple(flags),
                          bool(flags) or doc_type == "other", name_on_doc, tuple(reasons))
