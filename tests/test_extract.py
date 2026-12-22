import glob
import io

import pymupdf
import pytest
from conftest import DATA, att, photo

from hartley.extract import extract
from hartley.redact import contains_sensitive


def _pdf(text: str) -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text, fontsize=12)
    return doc.tobytes()


def _scanned_pdf(img_bytes: bytes) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=img_bytes)
    return doc.tobytes()


def test_text_pdf_extracted_and_redacted():
    r = extract(att("scan0003.pdf", "application/pdf", _pdf("Interest earned $12.50\nTFN 123 456 782")))
    assert r.ok and r.method == "pdf_text"
    assert "Interest earned" in r.text and "782" not in r.text
    assert r.findings["TFN"] == 1
    assert "782" not in "".join(p.get_text() for p in pymupdf.open(stream=r.redacted_bytes))


def test_scanned_pdf_falls_back_to_ocr_and_is_redacted():
    r = extract(att("scan.pdf", "application/pdf",
                    _scanned_pdf(photo(["Bank interest", "TFN 123 456 782"]))))
    assert r.ok and r.method == "pdf_ocr"
    assert "interest" in r.text.lower() and "782" not in r.text
    assert r.findings["TFN"] == 1


def test_photo_ocr_redacted():
    r = extract(att("IMG_4471.jpg", "image/jpeg", photo(["Donation receipt", "TFN 123 456 782"])))
    assert r.ok and r.method == "ocr"
    assert "donation" in r.text.lower() and "782" not in r.text
    assert r.redacted_bytes[:2] == b"\xff\xd8"


def test_png_photo_supported():
    r = extract(att("x.png", "image/png", photo(["Receipt total $20.00"], fmt="PNG")))
    assert r.ok and "receipt" in r.text.lower()


def test_blurry_photo_flagged_not_trusted():
    r = extract(att("IMG_1.jpg", "image/jpeg", photo(["Receipt total $20.00"], blur=6)))
    assert "unreadable" in r.flags


def test_sharp_photo_not_flagged():
    r = extract(att("IMG_2.jpg", "image/jpeg", photo(["Receipt total $20.00", "Officeworks"])))
    assert "unreadable" not in r.flags


def test_csv_redacted():
    data = b"date,desc,amount\n2025-08-01,Transfer BSB 000-111 Acc 87654321,50.00\n"
    r = extract(att("BankExport_Q2.csv", "text/csv", data))
    assert r.ok and r.method == "csv" and "Transfer" in r.text
    assert b"87654321" not in r.redacted_bytes and "87654321" not in r.text


def test_xlsx_redacted():
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["Sales", 1200])
    wb.active.append(["TFN", "123 456 782"])
    buf = io.BytesIO()
    wb.save(buf)
    r = extract(att("Sales_summary.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", buf.getvalue()))
    assert r.ok and r.method == "xlsx" and "Sales" in r.text and "782" not in r.text
    cells = [c.value for row in openpyxl.load_workbook(io.BytesIO(r.redacted_bytes)).active.iter_rows()
             for c in row]
    assert "123 456 782" not in cells


def test_docx_redacted():
    import docx
    d = docx.Document()
    d.add_paragraph("Rental summary")
    d.add_paragraph("Medicare 2123 45670 1")
    t = d.add_table(rows=1, cols=1)
    t.cell(0, 0).text = "TFN 123 456 782"
    buf = io.BytesIO()
    d.save(buf)
    r = extract(att("notes.docx",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buf.getvalue()))
    assert r.ok and r.method == "docx" and "Rental summary" in r.text
    assert "782" not in r.text and "45670" not in r.text
    out = docx.Document(io.BytesIO(r.redacted_bytes))
    assert "782" not in "".join(p.text for p in out.paragraphs) + out.tables[0].cell(0, 0).text


def test_type_detected_by_content_not_label():
    r = extract(att("statement", "application/octet-stream", _pdf("Dividend statement")))
    assert r.ok and r.method == "pdf_text"


@pytest.mark.parametrize("name,ctype,data", [
    ("archive.zip", "application/zip", b"PK\x03\x04junk"),
    ("photo.heic", "image/heic", b"\x00\x00\x00\x18ftypheic"),
    ("broken.pdf", "application/pdf", b"%PDF-1.4 truncated garbage"),
    ("empty.pdf", "application/pdf", b""),
])
def test_unsupported_or_broken_files_are_flagged_never_raise(name, ctype, data):
    r = extract(att(name, ctype, data))
    assert not r.ok and "needs_human" in r.flags and r.redacted_bytes is None and r.error


def test_redaction_failure_fails_closed(monkeypatch):
    import hartley.extract as ex
    from hartley.redact import RedactionError

    def boom(_):
        raise RedactionError("still sensitive")
    monkeypatch.setattr(ex, "redact_pdf", boom)
    r = extract(att("a.pdf", "application/pdf", _pdf("TFN 123 456 782")))
    assert not r.ok and r.redacted_bytes is None and "needs_human" in r.flags and r.text == ""


def test_repr_has_no_bytes():
    r = extract(att("a.pdf", "application/pdf", _pdf("hello")))
    assert "%PDF" not in repr(r)


def test_every_dataset_attachment_extracts_clean():
    import email
    from email import policy
    n = 0
    for f in sorted(glob.glob(str(DATA / "emails/eml/*.eml"))):
        m = email.message_from_binary_file(open(f, "rb"), policy=policy.default)
        for p in m.iter_attachments():
            data = p.get_payload(decode=True)
            r = extract(att(p.get_filename(), p.get_content_type(), data))
            assert r.ok or r.flags, f  # never a silent failure
            assert not contains_sensitive(r.text), f
            n += 1
    assert n == 180
