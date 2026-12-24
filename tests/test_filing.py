import hashlib
import os
from datetime import UTC, datetime

import pytest
from conftest import pdf_bytes

from hartley import filing
from hartley.audit import AuditLog
from hartley.filing import (
    FilingError,
    build_name,
    client_dir,
    file_atomic,
    park,
    undo_run,
)


def test_name_pattern_matches_case_study_example():
    assert build_name("C-0412", "2026-27", "bank_interest", "CBA", ".pdf") == "C-0412_2026-27_BankInterest_CBA.pdf"


@pytest.mark.parametrize("dt,label", [("income_statement", "IncomeStatement"), ("private_health", "PrivateHealth"),
                                      ("rental", "RentalStatement"), ("receipts", "Receipt"), ("other", "Other"),
                                      ("wfh_log", "WFHLog"), ("share_trades", "ShareTrades")])
def test_type_labels(dt, label):
    assert f"_{label}_" in build_name("C-0001", "2025-26", dt, "X", ".pdf")


def test_unsafe_characters_never_reach_the_path():
    n = build_name("C-0001", "2025-26", "bank_interest", "../../etc/passwd; rm -rf", ".pdf")
    assert "/" not in n and ".." not in n and " " not in n and n.endswith(".pdf")


def test_client_dir(tmp_path):
    from hartley.clients import Client
    c = Client("C-0004", "Nate Hossain", "Nate Hossain", "n@example.com", "employee", (), "Mei", ())
    assert client_dir(tmp_path, c, "2025-26") == tmp_path / "clients" / "C-0004_Nate_Hossain" / "2025-26"


def test_file_atomic_writes_verified_file_and_no_temp(tmp_path):
    p, status = file_atomic(tmp_path / "d", "a.pdf", b"%PDF hello")
    assert status == "filed" and p.read_bytes() == b"%PDF hello"
    assert [f.name for f in (tmp_path / "d").iterdir()] == ["a.pdf"]


def test_same_bytes_again_is_idempotent(tmp_path):
    file_atomic(tmp_path, "a.pdf", b"one")
    _p, status = file_atomic(tmp_path, "a.pdf", b"one")
    assert status == "already_filed" and len(list(tmp_path.iterdir())) == 1


def test_name_collision_with_different_bytes_gets_suffix_never_overwrites(tmp_path):
    p1, _ = file_atomic(tmp_path, "a.pdf", b"one")
    p2, _ = file_atomic(tmp_path, "a.pdf", b"two")
    p3, _ = file_atomic(tmp_path, "a.pdf", b"three")
    assert (p1.name, p2.name, p3.name) == ("a.pdf", "a_2.pdf", "a_3.pdf")
    assert p1.read_bytes() == b"one" and p2.read_bytes() == b"two"


def test_crash_during_move_leaves_nothing_half_filed(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk went away")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(FilingError):
        file_atomic(tmp_path / "d", "a.pdf", b"data")
    assert list((tmp_path / "d").iterdir()) == []


def test_failed_verification_leaves_nothing(tmp_path):
    with pytest.raises(FilingError):
        file_atomic(tmp_path, "a.pdf", b"data", verify=lambda b: False)
    assert list(tmp_path.iterdir()) == []


def test_readback_mismatch_is_caught(tmp_path, monkeypatch):
    real = filing._sha_of_file
    monkeypatch.setattr(filing, "_sha_of_file", lambda p: "0" * 64)
    with pytest.raises(FilingError):
        file_atomic(tmp_path, "a.pdf", b"data")
    monkeypatch.setattr(filing, "_sha_of_file", real)
    assert list(tmp_path.iterdir()) == []


def test_verify_redacted_rejects_identifier_in_csv_and_pdf():
    assert not filing.verify_redacted(".csv", b"tfn 123 456 782")
    assert filing.verify_redacted(".csv", b"total $5.00")
    assert filing.verify_redacted(".jpg", b"\xff\xd8anything")


def test_park_writes_file_and_reason(tmp_path):
    p = park(tmp_path, "NeedsHuman", "C-0004", "abc123_a.pdf", pdf_bytes("hello"), ["wrong_year", "year 2024-25"])
    assert p == tmp_path / "NeedsHuman" / "C-0004" / "abc123_a.pdf"
    why = (tmp_path / "NeedsHuman" / "C-0004" / "abc123_a.pdf.why.txt").read_text()
    assert "wrong_year" in why


def test_undo_moves_files_aside_and_is_repeatable(tmp_path):
    log = AuditLog(tmp_path / "audit" / "a.jsonl", run_id="r1", now=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    d = tmp_path / "clients" / "C-1_X" / "2025-26"
    p, _ = file_atomic(d, "a.pdf", b"one")
    log.write("filed", client="C-1", file=p.name, detail={"path": str(p.relative_to(tmp_path))})
    two = pdf_bytes("two")
    q = park(tmp_path, "NeedsHuman", "C-1", "b.pdf", two, ["x"])
    log.write("parked", client="C-1", file=q.name, detail={"path": str(q.relative_to(tmp_path))})
    assert undo_run(tmp_path, log, "r1") == 2
    assert not p.exists() and not q.exists()
    moved = list((tmp_path / "_undone" / "r1").rglob("*.pdf"))
    assert {m.read_bytes() for m in moved} == {b"one", two}
    assert undo_run(tmp_path, log, "r1") == 0
    assert [e["action"] for e in log.entries()].count("undone") == 2 and log.verify()
    assert hashlib.sha256(b"one").hexdigest()
