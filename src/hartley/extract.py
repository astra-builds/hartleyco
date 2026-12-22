"""Turn one attachment into redacted text + a redacted copy that is safe to save.

Every path redacts before returning. Anything that cannot be read or redacted
comes back ok=False with a flag and no bytes, so nothing is filed silently.
"""
from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from .mail import Attachment
from .redact import (
    PATTERNS,
    RedactionError,
    contains_sensitive,
    redact_image_detail,
    redact_pdf,
    redact_text,
)

BLUR_MIN = 120.0        # Laplacian variance below this = too blurry to trust (calibrated on test pack)
OCR_CONF_MIN = 0.70     # mean OCR confidence below this = unreadable
SCANNED_TEXT_MIN = 25   # fewer real characters than this in a PDF = treat as scan, OCR it


@dataclass(frozen=True)
class Extracted:
    ok: bool
    method: str                     # pdf_text | pdf_ocr | ocr | csv | xlsx | docx | none
    text: str                       # redacted
    findings: Counter
    flags: tuple[str, ...] = ()
    error: str = ""
    quality: dict = field(default_factory=dict)
    out_ext: str = ""               # extension of the redacted copy
    redacted_bytes: bytes | None = field(default=None, repr=False)


def _zero() -> Counter:
    return Counter({n: 0 for n, _ in PATTERNS})


def _fail(method: str, error: str, *flags: str) -> Extracted:
    return Extracted(False, method, "", _zero(), ("needs_human", *flags), error)


def _kind(a: Attachment) -> str:
    d, name = a.data, a.filename.lower()
    if d.startswith(b"%PDF"):
        return "pdf"
    if d.startswith((b"\xff\xd8", b"\x89PNG")):
        return "image"
    if d.startswith(b"PK"):
        if b"xl/" in d[:4000] or name.endswith(".xlsx"):
            return "xlsx"
        if b"word/" in d[:4000] or name.endswith(".docx"):
            return "docx"
        return "unsupported"
    if name.endswith((".csv", ".txt")) or a.content_type in ("text/csv", "text/plain"):
        return "csv"
    if name.endswith(".pdf") or a.content_type == "application/pdf":
        return "pdf"  # claims PDF but no header: let the PDF path report it as broken
    return "unsupported"


def extract(a: Attachment) -> Extracted:
    if not a.data:
        return _fail("none", "empty file")
    kind = _kind(a)
    try:
        if kind == "pdf":
            return _pdf(a.data)
        if kind == "image":
            return _image(a.data)
        if kind == "csv":
            return _csv(a.data)
        if kind == "xlsx":
            return _xlsx(a.data)
        if kind == "docx":
            return _docx(a.data)
        return _fail("none", f"unsupported file type ({a.content_type})", "unsupported_type")
    except RedactionError as e:
        return _fail(kind, str(e), "redaction_failed")
    except Exception as e:  # noqa: BLE001 - any parser crash must become a flag, not a silent loss
        return _fail(kind, f"could not read file: {type(e).__name__}", "unreadable")


# ---------- quality ----------
def _blur_score(img) -> float:
    g = np.asarray(img.convert("L"), dtype=np.float32)
    lap = -4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
    return float(lap.var())


def _image_quality(img_bytes: bytes, segs) -> tuple[dict, list[str]]:
    from .ocr import load_image
    img = load_image(img_bytes)
    conf = float(np.mean([s for _, _, s in segs])) if segs else 0.0
    q = {"blur": round(_blur_score(img), 1), "ocr_conf": round(conf, 3), "segments": len(segs)}
    flags = []
    if q["blur"] < BLUR_MIN or conf < OCR_CONF_MIN or not segs:
        flags.append("unreadable")
    return q, flags


# ---------- per type ----------
def _image(data: bytes) -> Extracted:
    red, found, segs, text = redact_image_detail(data)
    q, flags = _image_quality(data, segs)
    return Extracted(True, "ocr", text, found, tuple(flags), quality=q, out_ext=".jpg", redacted_bytes=red)


def _pdf(data: bytes) -> Extracted:
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001
        return _fail("pdf", "PDF is damaged or not a PDF", "unreadable")
    with doc:
        if doc.page_count == 0:
            return _fail("pdf", "PDF has no pages", "unreadable")
        raw = "".join(p.get_text() for p in doc)
        real = "".join(ch for ch in raw if ch.isalnum())
        has_images = any(p.get_images() for p in doc)
        if len(real) >= SCANNED_TEXT_MIN or not has_images:
            red, found = redact_pdf(data)
            with pymupdf.open(stream=red, filetype="pdf") as rd:
                text = "\n".join(p.get_text() for p in rd)
            return Extracted(True, "pdf_text", text, found, quality={"pages": doc.page_count},
                             out_ext=".pdf", redacted_bytes=red)

        # scanned PDF: OCR every page image, rebuild the PDF from redacted page images
        out, found, texts, flags, quals = pymupdf.open(), _zero(), [], set(), []
        for page in doc:
            png = page.get_pixmap(dpi=200).tobytes("png")
            red, c, segs, after = redact_image_detail(png)
            q, f = _image_quality(png, segs)
            quals.append(q)
            flags.update(f)
            found += c
            texts.append(after)
            np_ = out.new_page(width=page.rect.width, height=page.rect.height)
            np_.insert_image(np_.rect, stream=red)
        red_pdf = out.tobytes(deflate=True)
        found.update(_zero())
        return Extracted(True, "pdf_ocr", "\n".join(texts), found, tuple(sorted(flags)),
                         quality={"pages": doc.page_count, "page_quality": quals},
                         out_ext=".pdf", redacted_bytes=red_pdf)


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _csv(data: bytes) -> Extracted:
    text, found = redact_text(_decode(data))
    return Extracted(True, "csv", text, found, out_ext=".csv", redacted_bytes=text.encode())


def _xlsx(data: bytes) -> Extracted:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data))
    found, lines = _zero(), []
    for ws in wb.worksheets:
        lines.append(f"# {ws.title}")
        for row in ws.iter_rows():
            vals = []
            for c in row:
                if c.value is None:
                    continue
                if isinstance(c.value, str):
                    new, f = redact_text(c.value)
                    found += f
                    c.value = new
                elif isinstance(c.value, int) and contains_sensitive(str(c.value)):
                    found["TFN"] += 1
                    c.value = "[REDACTED]"
                vals.append(str(c.value))
            if vals:
                lines.append("\t".join(vals))
    buf = io.BytesIO()
    wb.save(buf)
    found.update(_zero())
    return Extracted(True, "xlsx", "\n".join(lines), found, out_ext=".xlsx", redacted_bytes=buf.getvalue())


def _docx(data: bytes) -> Extracted:
    import docx
    d = docx.Document(io.BytesIO(data))
    found, lines = _zero(), []

    def fix(par):
        nonlocal found
        new, f = redact_text(par.text)
        if new != par.text:
            found += f
            for i, run in enumerate(par.runs):
                run.text = new if i == 0 else ""
        if new.strip():
            lines.append(new)

    pars = list(d.paragraphs)
    for t in d.tables:
        for row in t.rows:
            for cell in row.cells:
                pars.extend(cell.paragraphs)
    for s in d.sections:
        pars.extend(s.header.paragraphs)
        pars.extend(s.footer.paragraphs)
    for p in pars:
        fix(p)
    buf = io.BytesIO()
    d.save(buf)
    found.update(_zero())
    return Extracted(True, "docx", "\n".join(lines), found, out_ext=".docx", redacted_bytes=buf.getvalue())
