from datetime import UTC, datetime

import pytest
from conftest import DATA, FIRM, interest_pdf, make_eml

from hartley.actions import ActionError, accept_document, dismiss, mark_signed
from hartley.audit import AuditLog


@pytest.fixture
def log(tmp_path):
    return AuditLog(tmp_path / "a.jsonl", run_id="dash", now=lambda: datetime(2026, 12, 1, tzinfo=UTC))


def test_mark_signed_is_audited_with_who(log):
    mark_signed(log, "C-0001", "Tash")
    e = log.entries()[0]
    assert (e["action"], e["client"], e["detail"]["by"]) == ("marked_signed", "C-0001", "Tash")


def test_accept_and_dismiss_record_what_and_who(log):
    accept_document(log, "C-0001", "NeedsHuman/C-0001/a.pdf", "Mei")
    dismiss(log, "C-0001", {"path": "NeedsHuman/C-0001/b.pdf"}, "Mei")
    dismiss(log, None, {"alert": "ab12cd34ef56ab78"}, "Linda")
    a, b, c = log.entries()
    assert a["action"] == "accepted" and a["detail"] == {"path": "NeedsHuman/C-0001/a.pdf", "by": "Mei"}
    assert b["action"] == "dismissed" and c["detail"]["alert"] == "ab12cd34ef56ab78" and c["client"] is None


@pytest.mark.parametrize("who", ["", "   ", None])
def test_actions_require_a_name(log, who):
    with pytest.raises(ActionError):
        mark_signed(log, "C-0001", who)
    assert log.entries() == []


def test_dismiss_needs_a_path_or_alert(log):
    with pytest.raises(ActionError):
        dismiss(log, "C-0001", {"whatever": 1}, "Mei")


def test_cli_processes_a_folder_and_reports_counts(tmp_path, capsys):
    from hartley.cli import main
    src = tmp_path / "eml"
    src.mkdir()
    (src / "0001.eml").write_bytes(make_eml(frm="Farhan Cooper <farhan.cooper0@example.com>",
                                            attachments=[("a.pdf", "application/pdf", interest_pdf(holder="Farhan Cooper"))]))
    (src / "0002.eml").write_bytes(make_eml(frm=f"Tash <{FIRM}>", to="Farhan <farhan.cooper0@example.com>", msg_id="<o@x>"))
    rc = main(["process", str(src), str(tmp_path / "out"), "--data", str(DATA)])
    out = capsys.readouterr().out
    assert rc == 0 and "filed: 1" in out and "emails: 2" in out
    rc = main(["process", str(src), str(tmp_path / "out"), "--data", str(DATA)])
    assert "already processed: 2" in capsys.readouterr().out
