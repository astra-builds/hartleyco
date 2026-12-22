"""Redaction on the real fictional dataset: every seeded TFN/Medicare must vanish."""
import csv
import email
import glob
import io
import re
from email import policy
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from hartley.ocr import ocr_text
from hartley.redact import contains_sensitive, redact_image, redact_pdf, redact_text

DATA = Path(__file__).resolve().parents[1] / "Hartley_Co_Full_Dataset"


def _digits(s):
    return re.sub(r"\D", "", s)


def needles():
    """All fake TFNs + Medicare numbers in the client master, digits only."""
    out = set()
    for r in csv.DictReader(open(DATA / "sheets/Clients.csv")):
        for k in ("tfn_FAKE", "medicare_FAKE"):
            if r[k].strip():
                out.add(_digits(r[k]))
    return out


def assert_no_needles(text):
    d = _digits(text)
    hit = [n for n in needles() if n in d]
    assert not hit, f"{len(hit)} identifier(s) survived"  # never print values


def test_every_email_body_is_clean_after_redaction():
    for f in sorted(glob.glob(str(DATA / "emails/eml/*.eml"))):
        m = email.message_from_file(open(f), policy=policy.default)
        body = m.get_body(preferencelist=("plain",))
        text = body.get_content() if body else ""
        red, _ = redact_text(text)
        assert not contains_sensitive(red), f
        # strip non-identifier numbers' influence: check only 9-10 digit runs
        for n in needles():
            assert n not in re.sub(r"[ \-.]", "", red), f


def _pdf_text(data: bytes) -> str:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return "".join(p.get_text() for p in doc)


@pytest.mark.parametrize("pdf", sorted(glob.glob(str(DATA / "clients/*/received_2025-26/*.pdf"))))
def test_redacted_pdf_has_no_identifiers_and_keeps_content(pdf):
    original = Path(pdf).read_bytes()
    red_bytes, _found = redact_pdf(original)
    text = _pdf_text(red_bytes)
    assert not contains_sensitive(text)
    for n in needles():
        assert n not in re.sub(r"[ \-.]", "", text)
    # money / words survive
    assert len(text) > 0.6 * len(_pdf_text(original))


def test_known_tfn_pdf_reports_finding():
    pdf = next(Path(DATA).glob("clients/C-0005_*/received_2025-26/IncomeStatement_2025-26.pdf"))
    _, found = redact_pdf(pdf.read_bytes())
    assert found["TFN"] >= 1


def _font(size):
    for p in ["/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
              "/usr/share/fonts/google-noto/NotoSans-Regular.ttf"]:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def _photo_with(text_lines) -> bytes:
    img = Image.new("RGB", (900, 400), "white")
    d = ImageDraw.Draw(img)
    for i, t in enumerate(text_lines):
        d.text((40, 40 + i * 90), t, fill="black", font=_font(48))
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def test_photo_tfn_is_blacked_out():
    photo = _photo_with(["Payment summary", "TFN 123 456 782", "Total $616.00"])
    assert "782" in ocr_text(photo)  # sanity: OCR can read it before
    red_bytes, found = redact_image(photo)
    after = ocr_text(red_bytes)
    assert found["TFN"] == 1
    assert "456" not in after and "782" not in after
    assert "616" in after  # rest still readable


def test_dataset_photos_survive_redaction_readable():
    for jpg in glob.glob(str(DATA / "clients/*/received_2025-26/*.jpg"))[:5]:
        red, _ = redact_image(Path(jpg).read_bytes())
        assert not contains_sensitive(ocr_text(red))
