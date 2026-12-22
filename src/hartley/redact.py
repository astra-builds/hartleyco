"""Detect and irreversibly redact Australian identifiers in text.

Runs BEFORE any logging, storage or AI call. Matching is by shape, never by
checksum (test data deliberately fails the TFN checksum). Findings report
counts per type only, never the values.
"""
from __future__ import annotations

import re
from collections import Counter

SEP = r"[ \-.]"
# A number must not continue into neighbouring digits (directly or via one separator).
_NO_DIGIT_BEFORE = r"(?<!\d)(?<!\d[ \-.])"
_NO_DIGIT_AFTER = r"(?![ \-.]?\d)"

# Order matters: labelled bank details first so their digits are not taken as a TFN.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("BSB", re.compile(r"(?i)(\bBSB\b[:#\s]*)(\d{3}[ \-]?\d{3})" + _NO_DIGIT_AFTER)),
    ("ACCOUNT", re.compile(
        r"(?i)(\b(?:acc(?:oun)?t?(?:\s*(?:number|no\.?|num|#))?|a/c)\b[:#.\s]*)"
        r"(\d(?:[ \-]?\d){5,9})" + _NO_DIGIT_AFTER)),
    ("MEDICARE", re.compile(
        _NO_DIGIT_BEFORE + r"()(\d{4}" + SEP + r"?\d{5}" + SEP + r"?\d(?:\s*/\s*\d)?)" + _NO_DIGIT_AFTER)),
    ("TFN", re.compile(
        _NO_DIGIT_BEFORE + r"()(\d{3}" + SEP + r"?\d{3}" + SEP + r"?\d{3})" + _NO_DIGIT_AFTER)),
]


def redact_text(text: str) -> tuple[str, Counter]:
    """Return (redacted_text, counts_by_type). Values are never returned."""
    found: Counter = Counter({name: 0 for name, _ in PATTERNS})
    for name, pat in PATTERNS:
        def _sub(m: re.Match[str], name: str = name) -> str:
            found[name] += 1
            return f"{m.group(1)}[{name}-REDACTED]"
        text = pat.sub(_sub, text)
    return text, found


def contains_sensitive(text: str) -> bool:
    """Final guard before any write/log/prompt: True if anything identifier-shaped survives."""
    return any(pat.search(text) for _, pat in PATTERNS)


class RedactionError(RuntimeError):
    """Raised when a redacted output still looks sensitive. Caller must park the item for a human."""


def _spans(text: str) -> list[tuple[str, int, int]]:
    """(type, start, end) of every identifier value in text, after earlier types are masked."""
    spans, masked = [], text
    for name, pat in PATTERNS:
        for m in pat.finditer(masked):
            s, e = m.span(2)
            spans.append((name, s, e))
        masked = pat.sub(lambda m: m.group(1) + "#" * len(m.group(2)), masked)
    return spans


# ---------- PDF: true redaction (text removed, not covered) ----------
def redact_pdf(data: bytes) -> tuple[bytes, Counter]:
    import pymupdf

    found: Counter = Counter({name: 0 for name, _ in PATTERNS})
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            lines: dict[tuple[int, int], list] = {}
            for w in page.get_text("words"):  # x0,y0,x1,y1,word,block,line,wordno
                lines.setdefault((w[5], w[6]), []).append(w)
            for words in lines.values():
                text, offsets = "", []
                for w in words:
                    if text:
                        text += " "
                    offsets.append((len(text), len(text) + len(w[4]), pymupdf.Rect(w[:4])))
                    text += w[4]
                for name, s, e in _spans(text):
                    found[name] += 1
                    for ws, we, rect in offsets:
                        if ws < e and we > s:
                            page.add_redact_annot(rect, fill=(0, 0, 0))
            page.apply_redactions()
        out = doc.tobytes(garbage=4, deflate=True)
    with pymupdf.open(stream=out, filetype="pdf") as check:
        if any(contains_sensitive(p.get_text()) for p in check):
            raise RedactionError("PDF still contains identifier-shaped text after redaction")
    return out, found


# ---------- Images: black boxes over OCR-located identifiers ----------
def redact_image(data: bytes) -> tuple[bytes, Counter]:
    out, found, _, _ = redact_image_detail(data)
    return out, found


def redact_image_detail(data: bytes):
    """Returns (redacted_jpeg, findings, ocr_segments_before, ocr_text_after)."""
    import io

    from PIL import ImageDraw

    from .ocr import load_image, ocr_segments, ocr_text

    found: Counter = Counter({name: 0 for name, _ in PATTERNS})
    img = load_image(data)
    segs = ocr_segments(img)
    draw = ImageDraw.Draw(img)

    def black(box, pad=6):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        draw.rectangle([min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad], fill="black")

    # 1) segment level
    for box, text, _ in segs:
        sp = _spans(text)
        for name, _, _ in sp:
            found[name] += 1
        if sp:
            black(box)
    # 2) row level: a number split across segments on one line
    rows: dict[int, list] = {}
    for box, text, _ in segs:
        cy = int(sum(p[1] for p in box) / 4 // 20)
        rows.setdefault(cy, []).append((min(p[0] for p in box), box, text))
    for row in rows.values():
        row.sort()
        joined = " ".join(t for _, _, t in row)
        if _spans(joined) and not any(_spans(t) for _, _, t in row):
            for name, _, _ in _spans(joined):
                found[name] += 1
            for _, box, t in row:
                if any(c.isdigit() for c in t):
                    black(box)

    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    out = buf.getvalue()
    after = ocr_text(out)
    if contains_sensitive(after):  # fail closed
        raise RedactionError("image still shows identifier-shaped text after redaction")
    return out, found, segs, after
