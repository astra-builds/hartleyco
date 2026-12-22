import glob
from email.message import EmailMessage

from conftest import DATA, FIRM

from hartley.mail import parse_eml


def test_basic_fields(eml):
    p = parse_eml(eml(subject="IMG", body="here you go"), firm_address=FIRM)
    assert p.message_id == "<t1@example.com>"
    assert p.from_addr == "ann@example.com" and p.from_name == "Ann Client"
    assert p.subject == "IMG" and "here you go" in p.body
    assert p.is_outgoing is False
    assert p.date.year == 2026


def test_attachments_extracted_in_memory(eml):
    p = parse_eml(eml(attachments=[("scan0003.pdf", "application/pdf", b"%PDF-1.4 x"),
                                   ("IMG_4471.jpg", "image/jpeg", b"\xff\xd8jpg")]), firm_address=FIRM)
    assert [a.filename for a in p.attachments] == ["scan0003.pdf", "IMG_4471.jpg"]
    assert p.attachments[0].data.startswith(b"%PDF")
    assert p.attachments[1].content_type == "image/jpeg"
    assert len(p.attachments[0].sha256) == 64


def test_tfn_in_body_subject_and_filename_redacted_at_parse(eml):
    p = parse_eml(eml(subject="TFN 123 456 782", body="My TFN is 123 456 782 if you need it",
                      attachments=[("tfn 123456782.pdf", "application/pdf", b"%PDF")]), firm_address=FIRM)
    blob = p.body + p.subject + p.attachments[0].filename + repr(p)
    assert "782" not in blob
    assert p.body_findings["TFN"] >= 1   # staff get told, without the number


def test_repr_never_includes_attachment_bytes(eml):
    p = parse_eml(eml(attachments=[("a.pdf", "application/pdf", b"%PDF SECRETBYTES")]), firm_address=FIRM)
    assert "SECRETBYTES" not in repr(p)


def test_html_only_body_is_converted_to_text():
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "a@example.com", FIRM, "x"
    m.set_content("<p>Hello <b>there</b></p>", subtype="html")
    p = parse_eml(m.as_bytes(), firm_address=FIRM)
    assert "Hello there" in p.body and "<b>" not in p.body


def test_forwarded_message_attachments_are_flattened(eml):
    inner = EmailMessage()
    inner["From"], inner["Subject"] = "bank@example.com", "statement"
    inner.set_content("see attached")
    inner.add_attachment(b"%PDF inner", maintype="application", subtype="pdf", filename="interest.pdf")
    outer = EmailMessage()
    outer["From"], outer["To"], outer["Subject"] = "ann@example.com", FIRM, "Fwd: statement"
    outer.set_content("fyi")
    outer.add_attachment(inner)
    p = parse_eml(outer.as_bytes(), firm_address=FIRM)
    assert [a.filename for a in p.attachments] == ["interest.pdf"]


def test_outgoing_detected(eml):
    p = parse_eml(eml(frm=f"Tash Kerr <{FIRM}>", to="Ann <ann@example.com>"), firm_address=FIRM)
    assert p.is_outgoing and p.to_addrs == ["ann@example.com"]


def test_missing_headers_do_not_crash():
    p = parse_eml(b"Subject: nothing\n\nbody only", firm_address=FIRM)
    assert p.from_addr == "" and p.message_id  # synthetic stable id
    assert parse_eml(b"Subject: nothing\n\nbody only", firm_address=FIRM).message_id == p.message_id


def test_whole_dataset_parses():
    files = sorted(glob.glob(str(DATA / "emails/eml/*.eml")))
    parsed = [parse_eml(open(f, "rb").read(), firm_address=FIRM) for f in files]
    assert len(parsed) == 319
    assert sum(not p.is_outgoing for p in parsed) == 190
    assert sum(len(p.attachments) for p in parsed) == 180
