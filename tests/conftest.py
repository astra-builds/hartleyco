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
