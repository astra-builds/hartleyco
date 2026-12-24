import json
from datetime import UTC, datetime

import pytest

from hartley.audit import AuditLog
from hartley.redact import RedactionError

T = lambda: datetime(2026, 12, 24, 10, 0, 0, tzinfo=UTC)


def test_entries_are_appended_with_who_what_when(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl", run_id="r1", now=T)
    log.write("filed", client="C-0004", file="C-0004_2025-26_BankInterest_X.pdf", detail={"doc_type": "bank_interest"})
    log.write("parked", client="C-0004", file="a.pdf", detail={"reasons": ["wrong_year"]})
    es = log.entries()
    assert [e["action"] for e in es] == ["filed", "parked"]
    assert es[0]["client"] == "C-0004" and es[0]["run_id"] == "r1" and es[0]["ts"].startswith("2026-12-24T10:00:00")
    assert es[1]["detail"]["reasons"] == ["wrong_year"] and [e["seq"] for e in es] == [1, 2]


def test_one_json_object_per_line(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", run_id="r1", now=T)
    log.write("x")
    log.write("y")
    lines = (tmp_path / "a.jsonl").read_text().splitlines()
    assert len(lines) == 2 and all(json.loads(line) for line in lines)


def test_entry_with_identifier_is_refused_and_nothing_written(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", run_id="r1", now=T)
    with pytest.raises(RedactionError):
        log.write("note", detail={"text": "client said TFN 123 456 782"})
    assert log.entries() == []


def test_hex_hashes_do_not_trigger_the_identifier_guard(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", run_id="r1", now=T)
    for _ in range(300):  # random hex often contains 9-digit runs; must never be refused
        log.write("filed", detail={"orig_sha256": "ab123456789cd" + "e" * 51, "text_key": "f123456789a" * 5})
    assert len(log.entries()) == 300


def test_message_id_is_stored_hashed(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", run_id="r1", now=T)
    log.write("email_done", message_id="<a.123.456.789@x.example>")
    e = log.entries()[0]
    assert "123.456.789" not in json.dumps(e) and len(e["msg"]) == 16
    assert AuditLog.msg_key("<a.123.456.789@x.example>") == e["msg"]


def test_chain_verifies_and_detects_edits_and_deletions(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p, run_id="r1", now=T)
    for i in range(4):
        log.write("step", detail={"i": i})
    assert log.verify()
    lines = p.read_text().splitlines()
    p.write_text("\n".join([lines[0], lines[1].replace('"i": 1', '"i": 9'), *lines[2:]]) + "\n")
    assert not AuditLog(p, run_id="r2", now=T).verify()
    p.write_text("\n".join([lines[0], *lines[2:]]) + "\n")  # a deleted line
    assert not AuditLog(p, run_id="r2", now=T).verify()


def test_reopening_continues_the_chain(tmp_path):
    p = tmp_path / "a.jsonl"
    AuditLog(p, run_id="r1", now=T).write("one")
    log2 = AuditLog(p, run_id="r2", now=T)
    log2.write("two")
    assert [e["seq"] for e in log2.entries()] == [1, 2] and log2.verify()
    assert [e["run_id"] for e in log2.entries()] == ["r1", "r2"]


def test_two_writers_at_once_keep_the_chain_intact(tmp_path):
    """The pipeline and the dashboard both append to the same log."""
    import threading
    p = tmp_path / "a.jsonl"
    def work(name):
        log = AuditLog(p, run_id=name, now=T)
        for i in range(40):
            log.write("step", detail={"i": i})
    ts = [threading.Thread(target=work, args=(f"w{n}",)) for n in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    log = AuditLog(p, run_id="check", now=T)
    assert len(log.entries()) == 160 and log.verify()


def test_alert_key_is_not_scanned_as_an_identifier(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", run_id="r1", now=T)
    for _ in range(200):
        log.write("dismissed", detail={"alert": "ab123456789cd" + "e" * 3})
