"""One-screen staff dashboard (Streamlit, local only).

Run:  HARTLEY_OUT=output/demo uv run streamlit run src/hartley/dashboard.py
Shows who is ready, who is missing what, who has not signed, and what needs a person.
It reads the audit log; staff can only tick/accept/dismiss and approve reminder drafts
(each recorded with a name). Approving does not send: a separate job sends approved
drafts only. There is deliberately no way to send anything to a client from this screen."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from hartley.actions import (
    ActionError,
    accept_document,
    approve_reminder,
    dismiss,
    mark_signed,
    reject_reminder,
)
from hartley.audit import AuditLog
from hartley.checklist import ClientView, build_view
from hartley.clients import load_clients
from hartley.config import load_config
from hartley.reminders import pending, plan_reminders

STAFF = ("Linda", "Raj", "Mei", "Sharon", "Tash")
STATUS = {
    "ready": "✅ Ready for preparation",
    "missing": "📄 Missing items",
    "waiting_signature": "✍️ Waiting on signature",
    "needs_human": "⚠️ Needs human check",
    "out_of_scope": "Outside the pilot",
}
FILTERS = {"All clients": None, "Ready for preparation": "ready", "Missing items": "missing",
           "Waiting on signature": "waiting_signature", "Needs human check": "needs_human"}
ICON = {"received": "✅", "check": "⚠️", "missing": "❌"}


def _paths():
    out = Path(os.environ.get("HARTLEY_OUT", "output/demo"))
    data = Path(os.environ.get("HARTLEY_DATA", "Hartley_Co_Full_Dataset"))
    today = date.fromisoformat(os.environ["HARTLEY_TODAY"]) if os.environ.get("HARTLEY_TODAY") else date.today()
    return out, data, today


def _heads_up(v: ClientView) -> str:
    bits = []
    if v.status == "waiting_signature" and v.waiting_since:
        bits.append(f"Waiting {v.days_waiting} days" + (" - OVERDUE" if v.signature_overdue else ""))
    if v.pause_reminders:
        bits.append("Reminders paused")
    n = sum(x.count for x in v.notes if not x.text.startswith("Has not sent"))
    if n:
        bits.append(f"{n} message note{'s' if n != 1 else ''}")
    return " · ".join(bits)


def _table(clients: list[ClientView]) -> pd.DataFrame:
    return pd.DataFrame([{
        "Client": f"{v.name} ({v.ref})", "Status": STATUS[v.status],
        "Documents": f"{v.received} of {v.total}", "Heads-up": _heads_up(v), "Still needed": ", ".join(v.missing),
        "Staff": v.staff, "Last email": v.last_email.strftime("%d %b %Y") if v.last_email else "-",
    } for v in clients])


def main() -> None:
    st.set_page_config(page_title="Hartley & Co - tax return readiness", layout="wide")
    out, data, today = _paths()
    log = AuditLog(out / "audit" / "audit.jsonl", run_id="dashboard")
    clients = load_clients(data)
    cfg = load_config(Path("config.toml"))
    view = build_view(clients, log.entries(), cfg, today=today)

    st.markdown("<style>.block-container{padding-top:1.2rem;padding-bottom:0.5rem}"
                "h1{padding:0 0 .2rem 0}</style>", unsafe_allow_html=True)
    top = st.columns([4, 1])
    with top[0]:
        st.title("Tax return readiness")
        st.caption("FICTIONAL TEST DATA - pilot. Nothing here sends anything to a client.")
    with top[1]:
        who = st.selectbox("I am", ["", *STAFF], key="who", help="Your name is recorded against anything you tick or accept.")

    c = view.counts
    cols = st.columns(4)
    for col, (label, key) in zip(cols, list(FILTERS.items())[1:], strict=True):
        col.metric(label, c[key])
    if c["out_of_scope"]:
        st.caption(f"{c['out_of_scope']} clients (companies and trusts) are outside this pilot.")

    if view.unassigned:
        with st.expander(f"⚠️ {len(view.unassigned)} items from unknown senders could not be matched to a client", expanded=False):
            for i, u in enumerate(view.unassigned):
                st.write(u.text)
                if st.button("Mark as looked at", key=f"un_dismiss_{i}", disabled=not who):
                    _do(lambda u=u: dismiss(log, None, u.key, who))

    _reminders(view, clients, log, cfg, today, who)

    choice = st.radio("Show", list(FILTERS), horizontal=True, key="filter", label_visibility="collapsed")
    want = FILTERS[choice]
    shown = [v for v in view.clients if v.status != "out_of_scope" and (want is None or v.status == want)]

    left, right = st.columns([3, 2])
    with left:
        if shown:
            st.dataframe(_table(shown), hide_index=True, width="stretch", height=min(500, 36 * (len(shown) + 1) + 3), column_config={
                "Client": st.column_config.TextColumn(width="medium"),
                "Staff": st.column_config.TextColumn(width="small"),
                "Status": st.column_config.TextColumn(width="medium"),
                "Documents": st.column_config.TextColumn(width="small"),
                "Still needed": st.column_config.TextColumn(width="large"),
                "Heads-up": st.column_config.TextColumn(width="medium"),
                "Last email": st.column_config.TextColumn(width="small")})
        else:
            st.success("Nobody in this group right now.")

    with right:
        if not shown:
            return
        refs = [v.ref for v in shown]
        if st.session_state.get("client") not in refs:
            st.session_state["client"] = refs[0]
        ref = st.selectbox("Open a client", refs, key="client",
                           format_func=lambda r: f"{view.by_ref[r].name} ({r})")
        with st.container(height=430, border=False):
            _detail(view.by_ref[ref], log, who)


def _reminders(view, clients, log: AuditLog, cfg, today, who: str) -> None:
    drafts = pending(plan_reminders(view, clients, log.entries(), cfg, today=today), log.entries())
    emails = [d for d in drafts if d.kind != "call"]
    calls = [d for d in drafts if d.kind == "call"]
    if emails:
        with st.expander(f"📨 {len(emails)} reminders ready for your OK - nothing goes to a client until you approve",
                         expanded=False):
            st.caption("Read each one, change the wording if you like, then Approve. Approved reminders are sent "
                       "by the system afterwards. 'Not now' skips it.")
            if st.button(f"Approve all {len(emails)} as written", key="rem_approve_all", disabled=not who):
                def all_():
                    for d in emails:
                        approve_reminder(log, d, who)
                _do(all_)
            for i, d in enumerate(emails):
                name = view.by_ref[d.ref].name if d.ref in view.by_ref else d.ref
                st.markdown(f"**{name} ({d.ref})** - {d.subject}  \n_to {d.to} · {', '.join(d.reasons)}_")
                body = st.text_area("Reminder text", d.body, key=f"rem_body_{i}", height=180,
                                    label_visibility="collapsed")
                cols = st.columns(2)
                if cols[0].button("Approve", key=f"rem_approve_{i}", disabled=not who,
                                  help=None if who else "Choose your name above first"):
                    _do(lambda d=d, body=body: approve_reminder(log, d, who, body=body))
                if cols[1].button("Not now", key=f"rem_reject_{i}", disabled=not who):
                    _do(lambda d=d: reject_reminder(log, d, who, reason="not now"))
    if calls:
        with st.expander(f"📞 Phone these clients ({len(calls)}) - 3 reminders sent with no reply", expanded=False):
            for d in calls:
                st.write(f"{d.subject} - " + "; ".join(d.reasons))


def _do(fn) -> None:
    try:
        fn()
    except ActionError as e:
        st.error(str(e))
        return
    st.rerun()


def _detail(v: ClientView, log: AuditLog, who: str) -> None:
    st.markdown(f"#### {v.name}")
    st.caption(f"{v.ref} · {v.type.replace('_', ' ')} · looked after by {v.staff} · {STATUS[v.status]}")

    if v.status == "waiting_signature":
        since = v.waiting_since.strftime("%d %b %Y") if v.waiting_since else "an unknown date"
        st.info(f"Return sent for signature on {since} ({v.days_waiting} days ago)"
                + (" - overdue." if v.signature_overdue else ".")
                + f" Signature reminders sent: {v.signature_reminders}.")
        if st.button("Mark as signed", key=f"sign_{v.ref}", disabled=not who,
                     help=None if who else "Choose your name above first"):
            _do(lambda: mark_signed(log, v.ref, who))

    st.markdown("**Documents**")
    for it in v.items:
        line = f"{ICON[it.state]} {it.label}"
        if it.note:
            line += f" _({it.note})_"
        st.markdown(line)
    if not v.items:
        st.markdown("_No checklist for this client._")
    if v.other_docs:
        st.caption(f"{v.other_docs} other document(s) received that are not on the checklist.")

    if v.issues:
        st.markdown("**A person needs to look at**")
        for i, issue in enumerate(v.issues):
            st.warning(issue.text)
            cols = st.columns(2)
            if issue.kind == "document" and cols[0].button("Accept this document", key=f"accept_{i}", disabled=not who):
                _do(lambda issue=issue: accept_document(log, v.ref, issue.key["path"], who))
            if cols[1].button("Mark as looked at", key=f"dismiss_{i}", disabled=not who):
                _do(lambda issue=issue: dismiss(log, v.ref, issue.key, who))

    if v.notes:
        st.markdown("**Messages from the client**")
        for j, n in enumerate(v.notes):
            st.write(n.text + (f" (x{n.count})" if n.count > 1 else ""))
            if n.keys and st.button("Mark as handled", key=f"note_{j}", disabled=not who):
                def clear(n=n):
                    for k in n.keys:
                        dismiss(log, v.ref, k, who)
                _do(clear)

    st.caption(f"Reminders sent so far: {v.reminders_sent}"
               + (" · reminders are paused for this client" if v.pause_reminders else "")
               + (f" · last email {v.last_email.strftime('%d %b %Y')}" if v.last_email else ""))


main()
