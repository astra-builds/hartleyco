from email.message import EmailMessage
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[1] / "Hartley_Co_Full_Dataset"
FIRM = "hartleyco.demo@gmail.com"


def make_eml(frm="Ann Client <ann@example.com>", to=f"Hartley & Co <{FIRM}>", subject="tax",
             body="hi", attachments=(), html=None, msg_id="<t1@example.com>") -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = frm, to, subject, msg_id
    m["Date"] = "Mon, 06 Jul 2026 09:00:00 +1000"
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    for name, ctype, data in attachments:
        main, sub = ctype.split("/")
        m.add_attachment(data, maintype=main, subtype=sub, filename=name)
    return m.as_bytes()


@pytest.fixture
def eml():
    return make_eml


def photo(lines, blur=0, size=(900, 400), fmt="JPEG") -> bytes:
    import io

    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    font = None
    for p in ["/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
              "/usr/share/fonts/google-noto/NotoSans-Regular.ttf"]:
        if Path(p).exists():
            font = ImageFont.truetype(p, 48)
            break
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    for i, t in enumerate(lines):
        d.text((40, 40 + i * 90), t, fill="black", font=font or ImageFont.load_default(48))
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


def att(name, ctype, data):
    import hashlib

    from hartley.mail import Attachment
    return Attachment(name, ctype, hashlib.sha256(data).hexdigest(), len(data), data)


def pdf_bytes(text: str) -> bytes:
    import pymupdf
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text, fontsize=12)
    return doc.tobytes()


def interest_pdf(holder="Nate Hossain", period="1 July 2025 - 30 June 2026", bank="Southern Star Bank", extra=""):
    return pdf_bytes(f"SAMPLE - FICTIONAL\n{bank} (fictional)\nFictional organisation - for software testing only\n"
                     f"Interest Summary {period}\nAccount holder: {holder}\nInterest earned $816.60\n{extra}")


@pytest.fixture(scope="session")
def inbox_run(tmp_path_factory):
    """The whole fictional inbox run once through the pipeline; shared by every test module."""
    import glob

    from hartley.clients import load_clients
    from hartley.config import Config
    from hartley.pipeline import Pipeline
    root = tmp_path_factory.mktemp("inbox") / "out"
    p = Pipeline(root, load_clients(DATA), Config(), run_id="full")
    outcomes = [p.process_email(Path(f).read_bytes()) for f in sorted(glob.glob(str(DATA / "emails/eml/*.eml")))]
    return root, p, outcomes
