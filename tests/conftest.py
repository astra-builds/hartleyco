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
