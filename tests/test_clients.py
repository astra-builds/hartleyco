import dataclasses

import pytest
from conftest import DATA, FIRM, make_eml

from hartley.clients import Client, load_clients, match_client
from hartley.mail import parse_eml


@pytest.fixture(scope="module")
def clients():
    return load_clients(DATA)


def _c(ref, name, email, entity=None):
    return Client(ref=ref, entity=entity or name, contact_name=name, email=email, type="employee",
                  profiles=("employee",), staff="Mei", required_docs=("Income statement",))


ROSTER = [_c("C-0001", "Farhan Cooper", "farhan@example.com"),
          _c("C-0002", "Mina Rahman", "mina@example.com"),
          _c("C-0003", "Sam Lee", "sam.lee@example.com"),
          _c("C-0004", "Sam Lee", "samuel.lee@example.com"),
          _c("C-0055", "Brodie Nguyen", "brodie@example.com", entity="Grind and Co Cafe Pty Ltd")]


def m(frm, subject="tax", to=f"Hartley <{FIRM}>"):
    return match_client(parse_eml(make_eml(frm=frm, subject=subject, to=to), firm_address=FIRM), ROSTER)


def test_load_has_all_clients_with_checklists(clients):
    assert len(clients) == 60
    c1 = next(c for c in clients if c.ref == "C-0001")
    assert c1.email == "farhan.cooper0@example.com"
    assert "Income statement" in c1.required_docs and "car_for_work" in c1.profiles


def test_loaded_clients_hold_no_identifiers(clients):
    fields = {f.name for f in dataclasses.fields(Client)}
    assert not fields & {"tfn", "tfn_FAKE", "medicare", "medicare_FAKE", "dob", "bank"}
    from hartley.redact import contains_sensitive
    assert not any(contains_sensitive(repr(c)) for c in clients)


def test_exact_email_is_automatic():
    r = m("Whoever <FARHAN@example.com>")
    assert (r.ref, r.method, r.needs_review) == ("C-0001", "email", False)


def test_known_name_from_unknown_address_needs_staff():
    r = m("Mina Rahman <mina.personal@example.com>")
    assert (r.ref, r.method, r.needs_review) == ("C-0002", "name", True)


def test_name_matches_two_clients_is_ambiguous():
    r = m("Sam Lee <sam@other.example.com>")
    assert r.ref is None and r.needs_review and set(r.candidates) == {"C-0003", "C-0004"}


def test_slightly_different_name_is_suggested_not_accepted():
    r = m("Farhan  COOPER (work) <fc@work.example.com>")
    assert r.ref == "C-0001" and r.needs_review


def test_subject_reference_is_suggestion_only():
    r = m("someone <x@example.com>", subject="Re: Your 2025-26 tax return - documents we need (C-0002)")
    assert (r.ref, r.method, r.needs_review) == ("C-0002", "subject_ref", True)


def test_email_wins_over_conflicting_subject_ref():
    r = m("<farhan@example.com>", subject="Re: docs (C-0002)")
    assert r.ref == "C-0001" and r.method == "email"


def test_company_contact_matches_company():
    assert m("<brodie@example.com>").ref == "C-0055"


def test_unknown_sender_has_no_match():
    r = m("Accounts <accounts@fictional-supplier.example>")
    assert r.ref is None and r.method == "none" and r.needs_review


def test_outgoing_matched_by_recipient():
    r = m(f"Tash <{FIRM}>", to="Mina <mina@example.com>")
    assert r.ref == "C-0002" and r.method == "email"


def test_every_dataset_client_email_matches(clients):
    import glob
    out = [match_client(parse_eml(open(f, "rb").read(), firm_address=FIRM), clients)
           for f in sorted(glob.glob(str(DATA / "emails/eml/*.eml")))]
    auto = [r for r in out if r.method == "email"]
    none = [r for r in out if r.ref is None]
    assert len(auto) == 315 and len(none) == 4
