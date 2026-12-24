from datetime import UTC, date, datetime

import pytest
from conftest import DATA

from hartley.audit import AuditLog
from hartley.checklist import DOC_ITEMS, build_view
from hartley.clients import Client, load_clients
from hartley.config import Config

TODAY = date(2027, 1, 19)
CFG = Config()


def client(ref="C-0001", name="Ann Client", typ="employee", docs=("Income statement", "Bank interest statement", "Private health tax statement"), staff="Mei"):
    return Client(ref, name, name, f"{ref}@example.com", typ, ("employee",), staff, docs)


@pytest.fixture
def log(tmp_path):
    return AuditLog(tmp_path / "a.jsonl", run_id="r1", now=lambda: datetime(2026, 12, 1, tzinfo=UTC))


def filed(log, ref, doc_type, name=None, path=None):
    name = name or f"{ref}_2025-26_{doc_type}.pdf"
    log.write("filed", client=ref, file=name, detail={"path": path or f"clients/{ref}/{name}", "doc_type": doc_type, "flags": []})


def parked(log, ref, doc_type, flags, name="ab12cd_x.pdf", path=None):
    log.write("parked", client=ref, file=name, detail={"path": path or f"NeedsHuman/{ref or 'UNMATCHED'}/{name}",
                                                       "doc_type": doc_type, "flags": flags, "reasons": ["flags: " + ", ".join(flags)]})


def email(log, ref, msg, flags=(), warnings=(), sent="2026-08-01T10:00:00+10:00", blocked=False, pause=False, atts=None):
    log.write("email_done", client=ref, message_id=msg, detail={"sent_at": sent, "flags": list(flags), "warnings": list(warnings),
                                                               "blocked": blocked, "pause_reminders": pause, "attachments": atts or {}})


def outgoing(log, ref, kind, sent="2026-08-01T10:00:00+10:00", msg="<o>"):
    log.write("skipped_outgoing", client=ref, message_id=msg + kind + sent, detail={"kind": kind, "sent_at": sent})


def view(log, *clients):
    return build_view(list(clients), log.entries(), CFG, today=TODAY)


def test_every_required_document_in_the_dataset_has_a_rule():
    names = {d for c in load_clients(DATA) for d in c.required_docs}
    assert names and names <= set(DOC_ITEMS), names - set(DOC_ITEMS)


def test_everything_received_is_ready(log):
    for t in ("income_statement", "bank_interest", "private_health"):
        filed(log, "C-0001", t)
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "ready" and (v.received, v.total) == (3, 3) and v.missing == []


def test_missing_items_are_named_in_the_clients_own_words(log):
    filed(log, "C-0001", "income_statement")
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "missing" and v.missing == ["Bank interest statement", "Private health tax statement"]
    assert (v.received, v.total) == (1, 3)


def test_client_who_sent_nothing_shows_missing_everything(log):
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "missing" and v.received == 0 and len(v.missing) == 3 and v.sent_nothing
    assert any("not sent any documents" in n.text.lower() for n in v.notes)


def test_wrong_year_document_needs_a_person_and_does_not_count(log):
    filed(log, "C-0001", "income_statement")
    parked(log, "C-0001", "bank_interest", ["wrong_year"])
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "needs_human" and v.received == 1
    assert {i.label: i.state for i in v.items}["Bank interest statement"] == "check"
    assert any("different financial year" in i.text for i in v.issues)


def test_parked_document_not_on_the_checklist_still_needs_a_look(log):
    parked(log, "C-0001", "other", ["non_tax"], name="ab12cd_IMG_9675.jpg")
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "needs_human" and "IMG_9675.jpg" in v.issues[0].text and "not a tax document" in v.issues[0].text.lower()


def test_duplicates_do_not_count_twice(log):
    filed(log, "C-0001", "income_statement")
    log.write("duplicate", client="C-0001", file="x.pdf", detail={"kind": "exact"})
    assert view(log, client()).by_ref["C-0001"].received == 1


def test_undone_filing_no_longer_counts(log):
    filed(log, "C-0001", "income_statement", path="clients/a.pdf")
    log.write("undone", client="C-0001", detail={"path": "clients/a.pdf", "was": "filed"})
    assert view(log, client()).by_ref["C-0001"].received == 0


def test_staff_can_accept_a_parked_document(log):
    parked(log, "C-0001", "bank_interest", ["incomplete"], path="NeedsHuman/C-0001/p.pdf")
    log.write("accepted", client="C-0001", detail={"path": "NeedsHuman/C-0001/p.pdf", "by": "Mei"})
    v = view(log, client()).by_ref["C-0001"]
    assert v.received == 1 and not v.issues and v.status == "missing"


def test_staff_can_dismiss_a_parked_document_it_does_not_count(log):
    parked(log, "C-0001", "bank_interest", ["wrong_year"], path="NeedsHuman/C-0001/p.pdf")
    log.write("dismissed", client="C-0001", detail={"path": "NeedsHuman/C-0001/p.pdf", "by": "Mei"})
    v = view(log, client()).by_ref["C-0001"]
    assert v.received == 0 and not v.issues


def test_ready_to_sign_sent_means_waiting_on_signature(log):
    for t in ("income_statement", "bank_interest", "private_health"):
        filed(log, "C-0001", t)
    outgoing(log, "C-0001", "ready_to_sign", "2026-08-03T22:59:00+10:00")
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "waiting_signature" and v.waiting_since == date(2026, 8, 3)
    assert v.days_waiting == (TODAY - date(2026, 8, 3)).days and v.signature_overdue


def test_recently_sent_return_is_waiting_but_not_overdue(log):
    outgoing(log, "C-0001", "ready_to_sign", "2027-01-10T09:00:00+11:00")
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "waiting_signature" and not v.signature_overdue and v.days_waiting == 9


def test_marking_signed_clears_the_wait_and_is_audited(log):
    outgoing(log, "C-0001", "ready_to_sign")
    log.write("marked_signed", client="C-0001", detail={"by": "Tash"})
    assert view(log, client()).by_ref["C-0001"].status != "waiting_signature"


def test_a_new_ready_to_sign_after_signing_reopens_the_wait(log):
    outgoing(log, "C-0001", "ready_to_sign", "2026-08-01T10:00:00+10:00")
    log.write("marked_signed", client="C-0001")
    outgoing(log, "C-0001", "ready_to_sign", "2026-09-01T10:00:00+10:00")
    assert view(log, client()).by_ref["C-0001"].status == "waiting_signature"


def test_signature_reminders_are_counted(log):
    outgoing(log, "C-0001", "ready_to_sign", "2026-08-01T10:00:00+10:00")
    outgoing(log, "C-0001", "signature_reminder", "2026-08-14T10:00:00+10:00")
    assert view(log, client()).by_ref["C-0001"].signature_reminders == 1


def test_document_reminders_counted_for_escalation(log):
    outgoing(log, "C-0001", "document_request")
    outgoing(log, "C-0001", "document_reminder", "2026-08-10T10:00:00+10:00")
    outgoing(log, "C-0001", "document_reminder", "2026-08-20T10:00:00+10:00")
    assert view(log, client()).by_ref["C-0001"].reminders_sent == 2


def test_blocked_email_needs_a_person_with_the_warning(log):
    email(log, "C-0001", "<m1>", flags=["prompt_injection"], warnings=["WARNING: this email contains instructions aimed at the system"], blocked=True)
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "needs_human" and "WARNING" in v.issues[0].text and v.issues[0].key == {"alert": AuditLog.msg_key("<m1>")}


def test_dismissing_an_alert_clears_it(log):
    email(log, "C-0001", "<m1>", flags=["prompt_injection"], warnings=["WARNING: x"], blocked=True)
    log.write("dismissed", client="C-0001", detail={"alert": AuditLog.msg_key("<m1>"), "by": "Linda"})
    assert view(log, client()).by_ref["C-0001"].status != "needs_human"


def test_questions_are_notes_not_status(log):
    for t in ("income_statement", "bank_interest", "private_health"):
        filed(log, "C-0001", t)
    email(log, "C-0001", "<m1>", flags=["tax_question"], warnings=["Client asked a tax question. Not answered by the system - accountant to reply."])
    email(log, "C-0001", "<m2>", flags=["tax_question"], warnings=["Client asked a tax question. Not answered by the system - accountant to reply."])
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "ready"
    assert len(v.notes) == 1 and v.notes[0].count == 2 and "tax question" in v.notes[0].text


def test_unhappy_client_pauses_reminders(log):
    email(log, "C-0001", "<m1>", flags=["unhappy_client"], warnings=["Client sounds unhappy"], pause=True)
    v = view(log, client()).by_ref["C-0001"]
    assert v.pause_reminders and any("unhappy" in n.text for n in v.notes)


def test_priority_needs_human_beats_waiting_beats_missing(log):
    outgoing(log, "C-0001", "ready_to_sign")
    assert view(log, client()).by_ref["C-0001"].status == "waiting_signature"
    parked(log, "C-0001", "other", ["non_tax"])
    assert view(log, client()).by_ref["C-0001"].status == "needs_human"


def test_out_of_scope_clients_are_shown_separately(log):
    v = view(log, client("C-0055", "Grind Cafe", "company", ("Business income summary",)), client())
    assert v.by_ref["C-0055"].status == "out_of_scope"
    assert v.counts["out_of_scope"] == 1 and v.counts["missing"] == 1


def test_unconfirmed_sender_doc_is_attributed_to_the_candidate_for_confirmation(log):
    parked(log, "C-0001", "bank_interest", ["client_unconfirmed"])
    v = view(log, client()).by_ref["C-0001"]
    assert v.status == "needs_human" and any("confirm" in i.text.lower() for i in v.issues)


def test_documents_nobody_could_match_are_listed_as_unassigned(log):
    parked(log, None, "bank_interest", ["client_unconfirmed"], name="ab12cd_stmt.pdf")
    email(log, None, "<ph>", flags=["phishing", "unknown_sender"], warnings=["WARNING: looks like a phishing/scam email"], blocked=True)
    v = view(log, client())
    assert len(v.unassigned) == 2 and any("phishing" in u.text for u in v.unassigned)
    assert v.counts["needs_human"] == 0   # not any one client's problem


def test_other_documents_received_are_counted_not_on_checklist(log):
    filed(log, "C-0001", "receipts")
    assert view(log, client()).by_ref["C-0001"].other_docs == 1


def test_last_email_date_and_counts_and_ordering(log):
    email(log, "C-0001", "<m1>", sent="2026-08-01T10:00:00+10:00")
    email(log, "C-0001", "<m2>", sent="2026-09-05T10:00:00+10:00")
    parked(log, "C-0002", "other", ["non_tax"])
    v = view(log, client(), client("C-0002", "Bob"), client("C-0003", "Cy"))
    assert v.by_ref["C-0001"].last_email == date(2026, 9, 5)
    assert next(c.ref for c in v.clients) == "C-0002"          # needs-human first
    assert v.counts == {"ready": 0, "missing": 2, "waiting_signature": 0, "needs_human": 1, "out_of_scope": 0}


def test_unknown_checklist_name_is_flagged_never_silently_satisfied(log):
    v = view(log, client(docs=("Mystery document",))).by_ref["C-0001"]
    assert v.items[0].state == "check" and "no rule" in v.items[0].note.lower()


# ---------------- the real inbox ----------------
def test_real_inbox_dashboard(inbox_run):
    _root, p, _ = inbox_run
    clients = load_clients(DATA)
    v = build_view(clients, p.log.entries(), CFG, today=TODAY)
    c = v.counts
    assert sum(c.values()) == 60 and c["out_of_scope"] == 8
    # every in-scope client who sent nothing is shown as missing everything, not silently 'ready'
    for ref in ("C-0009", "C-0013", "C-0020", "C-0036", "C-0043", "C-0047", "C-0052"):
        cv = v.by_ref[ref]
        assert cv.status == "missing" and cv.received == 0 and cv.sent_nothing, ref
    # the four returns sent for signature (the stale XPM list shows only three)
    assert {r for r, cv in v.by_ref.items() if cv.status == "waiting_signature"} == {"C-0006", "C-0017", "C-0019", "C-0022"}
    assert v.by_ref["C-0004"].status == "needs_human"          # the prompt-injection email
    assert v.by_ref["C-0008"].status == "needs_human"          # wrong-year statement
    assert v.by_ref["C-0046"].status == "needs_human"          # spouse's document
    assert any("phishing" in u.text.lower() for u in v.unassigned) and any("bank" in u.text.lower() for u in v.unassigned)
    assert sum(1 for cv in v.clients if cv.status == "ready") >= 1
