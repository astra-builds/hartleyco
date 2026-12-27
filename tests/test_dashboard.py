import csv
import re
import shutil
from pathlib import Path

import pytest
from conftest import DATA
from streamlit.testing.v1 import AppTest

from hartley.audit import AuditLog

APP = str(Path(__file__).resolve().parents[1] / "src" / "hartley" / "dashboard.py")
FOUR = ["Ready for preparation", "Missing items", "Waiting on signature", "Needs human check"]


@pytest.fixture
def app(inbox_run, tmp_path, monkeypatch):
    """A private copy of the processed inbox, so button tests never touch the shared run."""
    root, _, _ = inbox_run
    out = tmp_path / "out"
    shutil.copytree(root / "audit", out / "audit")
    monkeypatch.setenv("HARTLEY_OUT", str(out))
    monkeypatch.setenv("HARTLEY_DATA", str(DATA))
    monkeypatch.setenv("HARTLEY_TODAY", "2027-01-19")
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.out = out
    return at


def text(at):
    parts = [m.value for m in at.markdown] + [m.value for m in at.info] + [m.value for m in at.warning] + \
            [m.value for m in at.caption] + [m.value for m in at.success] + [t.value for t in at.title] + \
            [h.value for h in at.header] + [h.value for h in at.subheader]
    return "\n".join(str(p) for p in parts)


def metrics(at):
    return {m.label: int(m.value) for m in at.metric}


def pick(at, ref):
    at.radio(key="filter").set_value("All clients").run()
    at.selectbox(key="client").set_value(ref).run()
    return at


def test_opens_without_error_and_shows_the_four_numbers(app):
    assert not app.exception
    m = metrics(app)
    assert [k for k in m if k in FOUR] == FOUR
    assert sum(m[k] for k in FOUR) == 52
    assert "FICTIONAL TEST DATA" in text(app)


def test_numbers_match_the_checklist_logic(app):
    from datetime import date

    from hartley.checklist import build_view
    from hartley.clients import load_clients
    from hartley.config import Config
    v = build_view(load_clients(DATA), AuditLog(app.out / "audit" / "audit.jsonl", run_id="x").entries(), Config(), today=date(2027, 1, 19))
    m = metrics(app)
    assert (m["Ready for preparation"], m["Missing items"], m["Waiting on signature"], m["Needs human check"]) == \
           (v.counts["ready"], v.counts["missing"], v.counts["waiting_signature"], v.counts["needs_human"])


def test_filter_shows_only_that_group(app):
    app.radio(key="filter").set_value("Waiting on signature").run()
    df = app.dataframe[0].value
    assert len(df) == 4 and set(df["Status"]) == {"✍️ Waiting on signature"}


def test_client_who_sent_nothing_is_missing_everything(app):
    pick(app, "C-0020")
    t = text(app)
    assert "Has not sent any documents yet" in t and t.count("❌") >= 3 and "✅" not in t


def test_waiting_client_shows_days_and_overdue(app):
    pick(app, "C-0006")
    t = text(app)
    assert "sent for signature" in t and "overdue" in t.lower()


def test_mark_signed_needs_a_name_then_is_recorded(app):
    pick(app, "C-0006")
    assert app.button(key="sign_C-0006").disabled
    app.selectbox(key="who").set_value("Tash").run()
    app.button(key="sign_C-0006").click().run()
    assert not app.exception
    es = AuditLog(app.out / "audit" / "audit.jsonl", run_id="x").entries()
    assert es[-1]["action"] == "marked_signed" and es[-1]["client"] == "C-0006" and es[-1]["detail"]["by"] == "Tash"
    assert metrics(app)["Waiting on signature"] == 3


def test_accept_a_flagged_document_counts_it_and_clears_the_flag(app):
    pick(app, "C-0008")
    assert "different financial year" in text(app)
    app.selectbox(key="who").set_value("Mei").run()
    before = metrics(app)["Needs human check"]
    app.button(key="accept_0").click().run()
    es = AuditLog(app.out / "audit" / "audit.jsonl", run_id="x").entries()
    assert es[-1]["action"] == "accepted" and es[-1]["detail"]["by"] == "Mei"
    assert metrics(app)["Needs human check"] == before - 1


def test_dismiss_an_alert(app):
    pick(app, "C-0004")
    assert "WARNING" in text(app)
    app.selectbox(key="who").set_value("Linda").run()
    app.button(key="dismiss_0").click().run()
    assert AuditLog(app.out / "audit" / "audit.jsonl", run_id="x").entries()[-1]["action"] == "dismissed"


def test_nothing_on_screen_can_send_email(app):
    pick(app, "C-0020")
    labels = " ".join(b.label.lower() for b in app.button)
    assert "send" not in labels and "email" not in labels


def test_no_identifier_on_screen(app):
    needles = set()
    with open(DATA / "sheets/Clients.csv") as fh:
        for r in csv.DictReader(fh):
            for k in ("tfn_FAKE", "medicare_FAKE"):
                if r[k].strip():
                    needles.add(re.sub(r"\D", "", r[k]))
    for ref in ("C-0005", "C-0008", "C-0015", "C-0002"):
        pick(app, ref)
        digits = re.sub(r"\D", "", text(app) + str(app.dataframe[0].value.to_dict()))
        assert not [n for n in needles if n in digits], ref


def test_unassigned_items_are_called_out(app):
    labels = [e.label for e in app.expander]
    assert any("unknown senders" in lab and "could not be matched" in lab for lab in labels), labels
    t = text(app).lower()
    assert "phishing" in t and "bank" in t


def test_empty_system_still_opens(tmp_path, monkeypatch):
    monkeypatch.setenv("HARTLEY_OUT", str(tmp_path / "empty"))
    monkeypatch.setenv("HARTLEY_DATA", str(DATA))
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception and metrics(at)["Missing items"] == 52


def _entries(app):
    return AuditLog(app.out / "audit" / "audit.jsonl", run_id="x").entries()


def test_reminders_waiting_for_approval_are_listed(app):
    assert "reminders ready for your ok" in " ".join(e.label.lower() for e in app.expander)
    assert any(t.key and t.key.startswith("rem_body_") for t in app.text_area)


def test_approving_a_reminder_needs_a_name_and_sends_nothing(app):
    assert app.button(key="rem_approve_0").disabled
    app.selectbox(key="who").set_value("Tash").run()
    app.button(key="rem_approve_0").click().run()
    acts = [e["action"] for e in _entries(app)]
    assert acts[-1] == "reminder_approved" and "reminder_sent" not in acts
    assert _entries(app)[-1]["detail"]["by"] == "Tash"


def test_staff_can_edit_before_approving(app):
    app.selectbox(key="who").set_value("Tash").run()
    app.text_area(key="rem_body_0").set_value("Hi, short version please.").run()
    app.button(key="rem_approve_0").click().run()
    assert _entries(app)[-1]["detail"]["body"] == "Hi, short version please."


def test_not_now_records_a_rejection(app):
    app.selectbox(key="who").set_value("Linda").run()
    app.button(key="rem_reject_0").click().run()
    assert _entries(app)[-1]["action"] == "reminder_rejected"


def test_approve_all_records_one_approval_each(app):
    app.selectbox(key="who").set_value("Tash").run()
    n = sum(1 for t in app.text_area if t.key.startswith("rem_body_"))
    app.button(key="rem_approve_all").click().run()
    assert sum(e["action"] == "reminder_approved" for e in _entries(app)) == n


def test_phone_call_list_shown(app):
    assert "phone these clients" in " ".join(e.label.lower() for e in app.expander)
