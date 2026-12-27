"""Reliability: retries, alerts within 15 minutes, watchdog, kill-the-connection recovery, daily summary."""
import base64
import email
import os
import shutil
import stat
from datetime import UTC, datetime, timedelta
from email import policy

import pytest
from conftest import DATA, FIRM

from hartley.audit import AuditLog
from hartley.clients import load_clients
from hartley.config import Config
from hartley.pipeline import Pipeline
from hartley.reliability import (
    Alerter,
    State,
    check_health,
    daily_summary,
    retry,
    run_once,
)
from hartley.sources import FolderSource, GmailSource, SourceError

T0 = datetime(2027, 2, 2, 9, 0, tzinfo=UTC)
CFG = Config(alert_to=("ops@example.com",))


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class FakeTransport:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, to, subject, body):
        if self.fail:
            raise ConnectionError("down")
        self.sent.append((to, subject, body))


def no_sleep(_):
    pass


# ---------- retry ----------
def test_retry_succeeds_after_transient_failures():
    calls, waits = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("blip")
        return "ok"
    assert retry(flaky, attempts=3, base_delay=2, sleep=waits.append) == "ok"
    assert waits == [2, 4]                      # exponential backoff


def test_retry_gives_up_and_raises_last_error():
    with pytest.raises(ConnectionError):
        retry(lambda: (_ for _ in ()).throw(ConnectionError("down")), attempts=3, sleep=no_sleep)


# ---------- sources ----------
def test_folder_source_lists_and_fetches(tmp_path):
    (tmp_path / "b.eml").write_bytes(b"B")
    (tmp_path / "a.eml").write_bytes(b"A")
    (tmp_path / "x.txt").write_bytes(b"ignored")
    s = FolderSource(tmp_path)
    assert s.list_ids() == ["a.eml", "b.eml"] and s.fetch("b.eml") == b"B"


def test_folder_source_missing_folder_is_a_source_error(tmp_path):
    with pytest.raises(SourceError):
        FolderSource(tmp_path / "gone").list_ids()


class FakeGmail:
    """Mimics service.users().messages().list/get(...).execute() with two pages."""
    def __init__(self, raws, fail=False):
        self.raws, self.fail = raws, fail

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q=None, pageToken=None, maxResults=None):
        assert userId == "me"
        ids = sorted(self.raws)
        page = ids[:1] if pageToken is None else ids[1:]
        resp = {"messages": [{"id": i, "threadId": i} for i in page]}
        if pageToken is None and len(ids) > 1:
            resp["nextPageToken"] = "p2"
        return _Exec(resp, self.fail)

    def get(self, userId, id, format=None):
        assert format == "raw"
        return _Exec({"id": id, "raw": base64.urlsafe_b64encode(self.raws[id]).decode()}, self.fail)


class _Exec:
    def __init__(self, resp, fail):
        self.resp, self.fail = resp, fail

    def execute(self):
        if self.fail:
            raise OSError("network unreachable")
        return self.resp


def test_gmail_source_paginates_and_decodes_raw():
    s = GmailSource(FakeGmail({"m1": b"one", "m2": b"two"}))
    assert s.list_ids() == ["m1", "m2"] and s.fetch("m2") == b"two"


def test_gmail_failure_is_a_source_error():
    with pytest.raises(SourceError):
        GmailSource(FakeGmail({"m1": b"x"}, fail=True)).list_ids()


# ---------- alerter ----------
def test_alert_goes_to_recipients_once_per_incident(tmp_path):
    st, clock, t = State(tmp_path / "state.json"), Clock(), FakeTransport()
    a = Alerter(("ops@example.com",), t, st, now=clock)
    assert a.alert("mail", "Inbox unreachable", "details")
    clock.t += timedelta(minutes=5)
    assert not a.alert("mail", "Inbox unreachable", "details")          # no spam every 5 minutes
    clock.t += timedelta(minutes=61)
    assert a.alert("mail", "Inbox unreachable", "details")              # hourly re-alert while still broken
    assert [x[0] for x in t.sent] == ["ops@example.com", "ops@example.com"]


def test_alert_dedupe_survives_a_new_process(tmp_path):
    clock, t = Clock(), FakeTransport()
    Alerter(("ops@example.com",), t, State(tmp_path / "s.json"), now=clock).alert("mail", "x", "y")
    assert not Alerter(("ops@example.com",), t, State(tmp_path / "s.json"), now=clock).alert("mail", "x", "y")


def test_resolved_incident_sends_back_to_normal(tmp_path):
    st, t = State(tmp_path / "s.json"), FakeTransport()
    a = Alerter(("ops@example.com",), t, st, now=Clock())
    a.alert("storage", "Cannot save files", "d")
    a.resolve()
    assert "back to normal" in t.sent[-1][1].lower()
    a.resolve()
    assert len(t.sent) == 2                                             # only once


def test_alert_transport_failure_never_crashes_and_is_kept(tmp_path):
    st = State(tmp_path / "s.json")
    a = Alerter(("ops@example.com",), FakeTransport(fail=True), st, now=Clock())
    a.alert("mail", "x", "y")                                           # must not raise
    assert st.load()["unsent_alerts"]


def test_alert_text_has_no_identifiers(tmp_path):
    t = FakeTransport()
    Alerter(("ops@example.com",), t, State(tmp_path / "s.json"), now=Clock()).alert("mail", "x", "TFN 123 456 782")
    assert "782" not in t.sent[0][2]


# ---------- run_once ----------
def _pdf_only_emails(n):
    picked = []
    for f in sorted((DATA / "emails/eml").glob("*.eml")):
        m = email.message_from_bytes(f.read_bytes(), policy=policy.default)
        types = [p.get_content_type() for p in m.iter_attachments()]
        if types and all(t == "application/pdf" for t in types) and FIRM not in str(m["From"]):
            picked.append(f)
        if len(picked) == n:
            break
    return picked


@pytest.fixture
def inbox(tmp_path):
    d = tmp_path / "inbox"
    d.mkdir()
    for f in _pdf_only_emails(10):
        shutil.copy(f, d / f.name)
    return d


def _runner(tmp_path, source, clock=None, transport=None):
    clients = load_clients(DATA)
    root = tmp_path / "out"
    st = State(tmp_path / "state" / "state.json")
    t = transport or FakeTransport()
    alerter = Alerter(CFG.alert_to, t, st, now=clock or Clock())
    make = lambda: Pipeline(root, clients, CFG, run_id=f"r{len(st.load().get('runs', []))}", unattended=True)
    return root, st, alerter, make, t


def _snapshot(root):
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*")
                   if p.is_file() and "audit" not in p.parts and p.suffix != ".txt")
    return files


def _orphans(root):
    logged = {e["detail"].get("path") for e in AuditLog(root / "audit" / "audit.jsonl", run_id="x").entries()}
    return [f for f in _snapshot(root) if f not in logged]


def test_clean_run_processes_everything_and_records_success(tmp_path, inbox):
    _root, st, alerter, make, t = _runner(tmp_path, None)
    r = run_once(FolderSource(inbox), make, st, alerter, now=Clock(), sleep=no_sleep)
    assert r.ok and r.processed == 10 and t.sent == []
    assert st.load()["last_ok"] == T0.isoformat()
    r2 = run_once(FolderSource(inbox), make, st, alerter, now=Clock(), sleep=no_sleep)
    assert r2.ok and r2.processed == 0                                  # nothing twice


class DyingSource(FolderSource):
    """The inbox connection drops after `ok` fetches and stays down."""
    def __init__(self, folder, ok):
        super().__init__(folder)
        self.ok, self.n = ok, 0

    def fetch(self, mid):
        self.n += 1
        if self.n > self.ok:
            raise SourceError("connection reset")
        return super().fetch(mid)


def test_kill_mail_connection_mid_run_alerts_and_loses_nothing(tmp_path, inbox):
    base_root, base_st, base_a, base_make, _ = _runner(tmp_path / "base", None)
    run_once(FolderSource(inbox), base_make, base_st, base_a, now=Clock(), sleep=no_sleep)
    baseline = _snapshot(base_root)

    clock = Clock()
    root, st, alerter, make, t = _runner(tmp_path / "kill", None, clock)
    r = run_once(DyingSource(inbox, ok=4), make, st, alerter, now=clock, sleep=no_sleep)
    assert not r.ok and r.error_kind == "mail"
    assert len(t.sent) == 1 and clock() - T0 <= timedelta(minutes=15)    # human alerted within 15 min
    assert "inbox" in t.sent[0][1].lower()
    assert not list(root.rglob(".tmp-*")) and _orphans(root) == []       # nothing half-filed

    clock.t += timedelta(minutes=5)
    r = run_once(FolderSource(inbox), make, st, alerter, now=clock, sleep=no_sleep)
    assert r.ok and _snapshot(root) == baseline                          # nothing lost, nothing doubled
    assert "back to normal" in t.sent[-1][1].lower()


def test_kill_storage_mid_run_alerts_and_recovers_exactly(tmp_path, inbox):
    base_root, base_st, base_a, base_make, _ = _runner(tmp_path / "base", None)
    run_once(FolderSource(inbox), base_make, base_st, base_a, now=Clock(), sleep=no_sleep)
    baseline = _snapshot(base_root)

    clock = Clock()
    root, st, alerter, make, t = _runner(tmp_path / "kill", None, clock)

    class StorageDies(FolderSource):
        n = 0

        def fetch(self, mid):
            StorageDies.n += 1
            if StorageDies.n == 5:                      # storage "unplugged" mid-run
                for d in [root, *[p for p in root.rglob("*") if p.is_dir()]]:
                    os.chmod(d, stat.S_IRUSR | stat.S_IXUSR)
            return super().fetch(mid)
    try:
        r = run_once(StorageDies(inbox), make, st, alerter, now=clock, sleep=no_sleep)
    finally:
        for d in [root, *[p for p in root.rglob("*") if p.is_dir()]]:
            os.chmod(d, stat.S_IRWXU)
    assert not r.ok and r.error_kind == "storage"
    assert len(t.sent) == 1 and "sav" in t.sent[0][1].lower()
    assert not list(root.rglob(".tmp-*")) and _orphans(root) == []

    clock.t += timedelta(minutes=5)
    r = run_once(FolderSource(inbox), make, st, alerter, now=clock, sleep=no_sleep)
    assert r.ok and _snapshot(root) == baseline
    assert AuditLog(root / "audit" / "audit.jsonl", run_id="x").verify()


def test_inbox_unreachable_at_start_alerts(tmp_path):
    _root, st, alerter, make, t = _runner(tmp_path, None)
    r = run_once(FolderSource(tmp_path / "missing"), make, st, alerter, now=Clock(), sleep=no_sleep)
    assert not r.ok and r.error_kind == "mail" and len(t.sent) == 1


# ---------- watchdog ----------
def test_watchdog_quiet_while_runs_are_recent(tmp_path):
    st, t, clock = State(tmp_path / "s.json"), FakeTransport(), Clock()
    st.update(last_ok=T0.isoformat())
    clock.t += timedelta(minutes=10)
    assert check_health(st, Alerter(("ops@example.com",), t, st, now=clock), now=clock) and t.sent == []


def test_watchdog_alerts_when_no_successful_run_for_15_minutes(tmp_path):
    st, t, clock = State(tmp_path / "s.json"), FakeTransport(), Clock()
    st.update(last_ok=T0.isoformat())
    clock.t += timedelta(minutes=16)
    assert not check_health(st, Alerter(("ops@example.com",), t, st, now=clock), now=clock)
    assert len(t.sent) == 1 and "not" in t.sent[0][1].lower()


def test_watchdog_alerts_if_never_run(tmp_path):
    st, t = State(tmp_path / "s.json"), FakeTransport()
    assert not check_health(st, Alerter(("ops@example.com",), t, st, now=Clock()), now=Clock())


# ---------- daily summary ----------
def test_daily_summary_counts_today_in_plain_english(tmp_path, inbox):
    root, st, alerter, make, _t = _runner(tmp_path, None)
    run_once(FolderSource(inbox), make, st, alerter, now=Clock(), sleep=no_sleep)
    entries = AuditLog(root / "audit" / "audit.jsonl", run_id="x").entries()
    subject, body = daily_summary(entries, day=datetime.now(UTC).date(), state=st.load())
    assert "summary" in subject.lower()
    assert "emails processed: 10" in body.lower()
    assert "filed" in body.lower() and "dashboard" in body.lower()
    from hartley.redact import contains_sensitive
    assert not contains_sensitive(body)


def test_daily_summary_mentions_problems_today(tmp_path):
    st = State(tmp_path / "s.json")
    st.update(incidents_today=[{"kind": "mail", "at": T0.isoformat()}])
    _, body = daily_summary([], day=T0.date(), state=st.load())
    assert "problem" in body.lower() and "inbox" in body.lower()


# ---------- CLI (what the scheduler calls) ----------
def _cfg(tmp_path, alert=True):
    p = tmp_path / "config.toml"
    p.write_text('alert_to = ["ops@example.com"]\n' if alert else "")
    return str(p)


def test_cli_run_refuses_without_alert_recipient(tmp_path, inbox, capsys):
    from hartley.cli import main
    rc = main(["run", "--source", f"folder:{inbox}", "--out", str(tmp_path / "out"),
               "--state", str(tmp_path / "st"), "--config", _cfg(tmp_path, alert=False), "--data", str(DATA)])
    assert rc != 0 and "alert_to" in capsys.readouterr().out


def test_cli_run_health_summary_and_undo(tmp_path, inbox, capsys):
    from hartley.cli import main
    common = ["--out", str(tmp_path / "out"), "--state", str(tmp_path / "st"), "--config", _cfg(tmp_path), "--data", str(DATA)]
    assert main(["run", "--source", f"folder:{inbox}", *common]) == 0
    assert "processed: 10" in capsys.readouterr().out
    assert main(["health", *common]) == 0
    assert main(["daily-summary", *common]) == 0
    assert list((tmp_path / "st" / "alerts").glob("*.eml"))           # summary delivered to the alert outbox
    run_id = AuditLog(tmp_path / "out" / "audit" / "audit.jsonl", run_id="x").entries()[0]["run_id"]
    assert main(["undo", run_id, *common]) == 0
    assert "undone:" in capsys.readouterr().out
    assert not list((tmp_path / "out" / "clients").rglob("*.pdf"))


def test_cli_run_failure_returns_nonzero_and_alerts(tmp_path, capsys):
    from hartley.cli import main
    rc = main(["run", "--source", f"folder:{tmp_path / 'nope'}", "--out", str(tmp_path / "out"),
               "--state", str(tmp_path / "st"), "--config", _cfg(tmp_path), "--data", str(DATA)])
    assert rc == 2 and list((tmp_path / "st" / "alerts").glob("*.eml"))
