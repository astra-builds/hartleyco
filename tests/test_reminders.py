"""Reminder drafts: what is due, what it says, and that nothing goes out without approval."""
from datetime import UTC, date, datetime

import pytest
from test_checklist import client, email, filed, outgoing, parked

from hartley.actions import (
    ActionError,
    approve_reminder,
    reject_reminder,
    send_approved,
)
from hartley.audit import AuditLog
from hartley.checklist import DOC_ITEMS, build_view
from hartley.config import Config
from hartley.redact import contains_sensitive
from hartley.reminders import HELP, plan_reminders

TODAY = date(2027, 1, 19)
CFG = Config()


@pytest.fixture
def log(tmp_path):
    return AuditLog(tmp_path / "a.jsonl", run_id="r1", now=lambda: datetime(2027, 1, 19, tzinfo=UTC))


def plan(log, *clients, today=TODAY):
    clients = clients or (client(),)
    v = build_view(list(clients), log.entries(), CFG, today=today)
    return plan_reminders(v, list(clients), log.entries(), CFG, today=today)


def one(log, *clients, **kw):
    ds = plan(log, *clients, **kw)
    assert len(ds) == 1, ds
    return ds[0]


def iso(d):
    return f"{d}T10:00:00+10:00"


class FakeTransport:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, to, subject, body):
        if self.fail:
            raise ConnectionError("mail server down")
        self.sent.append((to, subject, body))


# ---------- what gets drafted ----------
def test_first_reminder_lists_exactly_what_is_missing_with_help(log):
    filed(log, "C-0001", "income_statement")
    d = one(log)
    assert d.kind == "documents" and d.level == 1 and d.to == "C-0001@example.com"
    assert "Bank interest statement" in d.body and "Private health tax statement" in d.body
    assert "Income statement" not in d.body.split("still need")[1]       # received item not chased
    assert HELP["Bank interest statement"] in d.body                     # idea 3: where to find it
    assert "tax file number" in d.body.lower()                           # never email your TFN


def test_every_checklist_item_has_help_text():
    assert set(DOC_ITEMS) <= set(HELP)


def test_client_who_sent_nothing_gets_a_reminder_for_everything(log):
    d = one(log)
    assert all(lbl in d.body for lbl in client().required_docs)


@pytest.mark.parametrize("setup", ["ready", "paused", "out_of_scope"])
def test_no_reminder_when_not_appropriate(log, setup):
    c = client()
    if setup == "ready":
        for t in ("income_statement", "bank_interest", "private_health"):
            filed(log, "C-0001", t)
    if setup == "paused":
        email(log, "C-0001", "<m1>", pause=True, sent=iso("2026-12-01"))
    if setup == "out_of_scope":
        c = client(typ="company")
    assert plan(log, c) == []


def test_cadence_not_due_soon_after_last_reminder(log):
    outgoing(log, "C-0001", "document_request", sent=iso("2027-01-16"))
    assert plan(log) == []                                                # idea 1: schedule


def test_cadence_due_after_a_week(log):
    outgoing(log, "C-0001", "document_request", sent=iso("2027-01-10"))
    assert one(log).level == 1


def test_not_chased_while_client_is_actively_emailing(log):
    email(log, "C-0001", "<m1>", sent=iso("2027-01-18"))
    assert plan(log) == []


def test_escalation_continues_from_real_history(log):
    outgoing(log, "C-0001", "document_request", sent=iso("2026-11-01"))
    outgoing(log, "C-0001", "document_reminder", sent=iso("2026-12-01"), msg="<a>")
    d = one(log)
    assert d.level == 2
    assert "second" in d.body.lower() or "follow" in d.body.lower()


def test_third_reminder_says_we_will_call(log):
    for i, day in enumerate(("2026-10-01", "2026-11-01", "2026-12-01")):
        outgoing(log, "C-0001", "document_reminder" if i else "document_request", sent=iso(day), msg=f"<{i}>")
    d = one(log)                                   # request + 2 reminders sent -> this is reminder 3
    assert d.level == 3 and "call" in d.body.lower()


def test_after_three_reminders_flag_a_phone_call_not_an_email(log):
    for i, day in enumerate(("2026-10-01", "2026-10-20", "2026-11-10", "2026-12-01")):
        outgoing(log, "C-0001", "document_reminder" if i else "document_request", sent=iso(day), msg=f"<{i}>")
    d = one(log)
    assert d.kind == "call" and d.to is None and d.body == ""
    assert "phone" in " ".join(d.reasons).lower()


def test_send_back_with_reason_for_fixable_problems(log):
    parked(log, "C-0001", "bank_interest", ["wrong_year"])               # idea 2
    d = one(log)
    assert "different financial year" in d.body
    assert "1 July 2025" in d.body and "30 June 2026" in d.body


def test_internal_flags_are_never_told_to_the_client(log):
    parked(log, "C-0001", "bank_interest", ["client_unconfirmed"])
    parked(log, "C-0001", "other", ["redaction_failed"], name="zz.pdf")
    d = one(log)
    assert "confirm" not in d.body.lower() and "private numbers" not in d.body.lower()


def test_signature_reminder_when_overdue(log):
    for t in ("income_statement", "bank_interest", "private_health"):
        filed(log, "C-0001", t)
    outgoing(log, "C-0001", "ready_to_sign", sent=iso("2026-12-20"))
    d = one(log)
    assert d.kind == "signature" and "sign" in d.body.lower()


def test_drafts_are_safe_text(log):
    email(log, "C-0001", "<m>", flags=["tfn_in_email"], sent=iso("2026-12-01"))
    d = one(log)
    assert not contains_sensitive(d.subject + d.body)
    for banned in ("claim", "deduct", "refund will"):
        assert banned not in d.body.lower()                               # no tax advice


def test_draft_id_is_stable_and_changes_with_content(log):
    a = one(log)
    assert a.draft_id == one(log).draft_id
    filed(log, "C-0001", "income_statement")
    assert one(log).draft_id != a.draft_id


# ---------- approval and sending ----------
def test_approval_needs_a_name(log):
    with pytest.raises(ActionError):
        approve_reminder(log, one(log), by="")


def test_nothing_is_sent_without_approval(log):
    t = FakeTransport()
    assert send_approved(log, plan(log), t, config=CFG) == 0 and t.sent == []


def test_approved_draft_is_sent_once(log):
    d = one(log)
    approve_reminder(log, d, by="Tash")
    t = FakeTransport()
    assert send_approved(log, [d], t, config=CFG) == 1
    assert send_approved(log, [d], t, config=CFG) == 0
    assert len(t.sent) == 1 and t.sent[0][0] == d.to
    assert any(e["action"] == "reminder_sent" and e["detail"]["by"] == "Tash" for e in log.entries())


def test_staff_edit_is_what_gets_sent(log):
    d = one(log)
    approve_reminder(log, d, by="Tash", body=d.body + "\nThanks, Tash")
    t = FakeTransport()
    send_approved(log, [d], t, config=CFG)
    assert t.sent[0][2].endswith("Thanks, Tash")


def test_rejected_draft_is_never_sent(log):
    d = one(log)
    approve_reminder(log, d, by="Tash")
    reject_reminder(log, d, by="Linda", reason="I'll call her myself")
    t = FakeTransport()
    assert send_approved(log, [d], t, config=CFG) == 0


def test_call_flags_cannot_be_sent(log):
    for i, day in enumerate(("2026-10-01", "2026-10-20", "2026-11-10", "2026-12-01")):
        outgoing(log, "C-0001", "document_reminder" if i else "document_request", sent=iso(day), msg=f"<{i}>")
    d = one(log)
    with pytest.raises(ActionError):
        approve_reminder(log, d, by="Tash")


def test_send_failure_is_logged_and_retried_later(log):
    d = one(log)
    approve_reminder(log, d, by="Tash")
    assert send_approved(log, [d], FakeTransport(fail=True), config=CFG) == 0
    assert any(e["action"] == "reminder_send_failed" for e in log.entries())
    t = FakeTransport()
    assert send_approved(log, [d], t, config=CFG) == 1


def test_sent_reminder_counts_toward_escalation_and_resets_cadence(log):
    d = one(log)
    approve_reminder(log, d, by="Tash")
    send_approved(log, [d], FakeTransport(), config=CFG)
    assert plan(log) == []                                               # just sent: not due
    later = plan(log, today=date(2027, 1, 27))
    assert later and later[0].level == 2


def test_approved_body_with_identifier_is_refused(log):
    d = one(log)
    from hartley.redact import RedactionError
    with pytest.raises(RedactionError):
        approve_reminder(log, d, by="Tash", body=d.body + " TFN 123 456 782")


def test_pending_hides_drafts_already_decided(log):
    from hartley.reminders import pending
    c1, c2 = client("C-0001"), client("C-0002")
    ds = plan(log, c1, c2)
    approve_reminder(log, ds[0], by="Tash")
    reject_reminder(log, ds[1], by="Linda", reason="calling")
    assert pending(ds, log.entries()) == []
    assert len(pending(ds, [])) == 2


def test_draft_id_that_happens_to_look_like_a_tfn_can_still_be_approved_and_sent(log):
    import dataclasses
    d = dataclasses.replace(one(log), draft_id="123456782abcdef0")   # hex id with a TFN-shaped digit run
    approve_reminder(log, d, by="Tash")
    assert send_approved(log, [d], FakeTransport(), config=CFG) == 1


# ---------- outbox (local "sent folder" until Gmail send permission is granted) ----------
def test_outbox_writes_a_real_email_file(tmp_path, log):
    import email
    from email import policy

    from hartley.outbox import OutboxTransport
    box = OutboxTransport(tmp_path / "outbox", from_addr="hartleyco.demo@gmail.com")
    box.send("ann@example.com", "Documents still needed", "Hi Ann,\nPlease send it.")
    files = list((tmp_path / "outbox").glob("*.eml"))
    assert len(files) == 1
    m = email.message_from_bytes(files[0].read_bytes(), policy=policy.default)
    assert m["To"] == "ann@example.com" and m["From"] == "hartleyco.demo@gmail.com"
    assert "Please send it." in m.get_body().get_content()


def test_outbox_refuses_identifiers(tmp_path):
    from hartley.outbox import OutboxTransport
    from hartley.redact import RedactionError
    with pytest.raises(RedactionError):
        OutboxTransport(tmp_path / "o", from_addr="f@example.com").send("a@example.com", "x", "TFN 123 456 782")
    assert not list((tmp_path / "o").glob("*.eml")) if (tmp_path / "o").exists() else True


def test_cli_send_reminders_sends_only_approved(tmp_path, capsys, monkeypatch):
    from conftest import DATA

    from hartley.cli import main
    out = tmp_path / "out"
    alog = AuditLog(out / "audit" / "audit.jsonl", run_id="t")
    clients = [c for c in __import__("hartley.clients", fromlist=["x"]).load_clients(DATA) if c.ref in ("C-0001", "C-0004")]
    v = build_view(clients, alog.entries(), CFG, today=TODAY)
    ds = plan_reminders(v, clients, alog.entries(), CFG, today=TODAY)
    approve_reminder(alog, ds[0], by="Tash")
    assert main(["send-reminders", str(out), "--data", str(DATA), "--today", "2027-01-19",
                 "--outbox", str(tmp_path / "sent")]) == 0
    assert len(list((tmp_path / "sent").glob("*.eml"))) == 1
    assert "sent: 1" in capsys.readouterr().out


def test_replace_only_reminder_has_no_empty_list(log):
    filed(log, "C-0001", "income_statement")
    filed(log, "C-0001", "private_health")
    filed(log, "C-0001", "bank_interest", name="old.pdf")
    parked(log, "C-0001", "bank_interest", ["wrong_year"])
    d = one(log)
    assert "still need:" not in d.body
    assert "need replacing" in d.body and "different financial year" in d.body
