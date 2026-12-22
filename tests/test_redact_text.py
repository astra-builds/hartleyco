"""Redaction of identifiers in plain text. Fake test values only."""
import pytest

from hartley.redact import contains_sensitive, redact_text

ACCEPT_TFN = "123 456 782"  # acceptance-test TFN from the case study


@pytest.mark.parametrize("tfn", [
    "123 456 782", "123456782", "123-456-782", "123.456.782",
    "555 666 777",  # checksum-invalid, must still match
])
def test_tfn_shapes_are_redacted(tfn):
    out, found = redact_text(f"My TFN is {tfn} if you need it.")
    assert tfn not in out
    assert "[TFN-REDACTED]" in out
    assert found["TFN"] == 1


def test_tfn_printed_on_document_label():
    out, _ = redact_text("Employee: X\nTFN: 321 654 987\nGross payments $72,440.10")
    assert "321 654 987" not in out
    assert "$72,440.10" in out  # money untouched


@pytest.mark.parametrize("medicare", ["2123 45670 1", "2123456701", "2123 45670 1/1"])
def test_medicare_redacted(medicare):
    out, found = redact_text(f"Medicare: {medicare}")
    assert "2123" not in out and "45670" not in out
    assert found["MEDICARE"] == 1


def test_bsb_and_account_redacted():
    out, found = redact_text("Refund bank: BSB 000-111 Acc 87654321")
    assert "000-111" not in out and "87654321" not in out
    assert found["BSB"] == 1 and found["ACCOUNT"] == 1


def test_account_number_variants():
    for s in ["Account number: 12345678", "A/C 123456789", "account no. 1234 5678"]:
        out, found = redact_text(s)
        assert found["ACCOUNT"] == 1, s
        assert "5678" not in out, s


def test_ordinary_content_untouched():
    s = ("Phone 0491 570 006. Total $616.00. Inv7067. Period 1 July 2025 - 30 June 2026. "
         "ABN 12 345 678 901. Postcode QLD 4019. 350 hrs")
    out, found = redact_text(s)
    assert out == s
    assert sum(found.values()) == 0


def test_tfn_inside_longer_number_not_partially_matched():
    _out, found = redact_text("Ref 1234567890123")
    assert found["TFN"] == 0


def test_contains_sensitive_guard():
    assert contains_sensitive(f"x {ACCEPT_TFN} y")
    assert contains_sensitive("Medicare 2123456701")
    assert not contains_sensitive("[TFN-REDACTED] and $616.00")


def test_findings_never_contain_values():
    _, found = redact_text(f"TFN {ACCEPT_TFN}")
    assert ACCEPT_TFN not in repr(found)
