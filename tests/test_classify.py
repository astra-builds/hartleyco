import glob
import hashlib
import re
from pathlib import Path

import pytest
from conftest import DATA

from hartley.classify import classify, fy_of_date
from hartley.clients import Client


def cl(name="Farhan Cooper", entity=None):
    return Client("C-0001", entity or name, name, "f@example.com", "employee", ("employee",), "Mei", ())


def doc(org, body):
    return f"SAMPLE - FICTIONAL\n{org}\nFictional organisation - for software testing only\n{body}\n"


@pytest.mark.parametrize("text,expected", [
    (doc("Gumtree Hotels (fictional employer)", "Income Statement - 1 July 2025 - 30 June 2026\nEmployee: Farhan Cooper"), "income_statement"),
    (doc("Southern Star Bank (fictional)", "Interest Summary 1 July 2025 - 30 June 2026\nAccount holder: Farhan Cooper\nInterest earned $1.00"), "bank_interest"),
    (doc("Coral Coast Bank (fictional)", "Annual Interest Statement 2025-26\nBorrower: Farhan Cooper\nLoan purpose: Investment property\nInterest charged $2.00"), "loan_interest"),
    (doc("Southern Cross Share Registry (fictional)", "Dividend Statement\nShareholder: Farhan Cooper\nPayment date: 25 March 2026\nFranking credit $1"), "dividends"),
    (doc("Bluegum Online Broking (fictional)", "Sell Confirmation\nAccount: Farhan Cooper\nTrade date: 1 February 2026"), "share_trades"),
    (doc("Wattle ETF Funds (fictional)", "AMIT Member Annual Statement 2025-26\nInvestor: Farhan Cooper"), "managed_fund"),
    (doc("Gumtree Coin Exchange (fictional)", "Transaction report 1 July 2025 - 30 June 2026\nCustomer: Farhan Cooper\nDisposals (AUD) $1"), "crypto"),
    (doc("Bayside Property Management (fictional)", "End of Financial Year Statement 2025-26 (page 1 of 1)\nOwner: Farhan Cooper\nRent received $1"), "rental"),
    (doc("Quantum Quantity Surveyors (fictional)", "Tax Depreciation Schedule\nOwner: Farhan Cooper\nDivision 40"), "depreciation"),
    (doc("Kookaburra Health Fund (fictional)", "Private Health Insurance Tax Statement 2025-26\nMember: Farhan Cooper"), "private_health"),
    (doc("Helping Hands Charity (fictional DGR)", "Tax Deductible Receipt\nDonor: Farhan Cooper\nDonation $50.00\nDate 1/9/2025"), "donations"),
    ("TOOLSHED HARDWARE (fictional)\nDate21/02/2026\nDrill set\n$289.00\nTOTAL\n$488.00", "receipts"),
    (doc("Self-prepared (client)", "Car logbook summary (12 weeks)\nDriver: Farhan Cooper\nBusiness use % 37%"), "logbook"),
    ("WFH diary (handwritten)\nJul-Dec:~6hrs/wk\ntotal?? maybe 350 hrs", "wfh_log"),
    (doc("Grainline Carpentry", "Income summary 2025-26\nBusiness: Grainline Carpentry\nTotal sales (incl GST) $1"), "business_income"),
    ("BEAN THERE SUPPLIES (fictional)\nInv7067\nGoods\n$560.00\nGST\n$56.00\nTOTAL\n$616.00", "supplier_invoice"),
    ("Date,Amount,Payee,Description\n2025-12-18,-1883.1,Unknown transfer,\n", "bank_export"),
])
def test_types(text, expected):
    assert classify(text, client=cl(), fy="2025-26").doc_type == expected


def test_personal_photo_is_non_tax():
    r = classify("Happy birthday Nana!!\nlove from all of us xx", client=cl(), fy="2025-26")
    assert r.doc_type == "other" and "non_tax" in r.flags and r.needs_human


def test_unrecognised_tax_looking_doc_is_other_for_human():
    r = classify(doc("Some Co", "Statement of account\nAmount $12.00"), client=cl(), fy="2025-26")
    assert r.doc_type == "other" and r.needs_human


@pytest.mark.parametrize("d,fy", [("2025-07-01", "2025-26"), ("2026-06-30", "2025-26"),
                                  ("2026-07-01", "2026-27"), ("2025-06-30", "2024-25")])
def test_fy_of_date(d, fy):
    from datetime import date
    assert fy_of_date(date.fromisoformat(d)) == fy


def test_wrong_year_flagged():
    r = classify(doc("Coral Coast Bank (fictional)", "Interest Summary 1 July 2024 - 30 June 2025\nAccount holder: Farhan Cooper"),
                 client=cl(), fy="2025-26")
    assert r.fy_detected == "2024-25" and "wrong_year" in r.flags and r.needs_human


def test_year_from_content_dates_not_filename():
    r = classify(doc("Southern Cross Share Registry (fictional)", "Dividend Statement\nShareholder: Farhan Cooper\nPayment date: 25 March 2026"),
                 client=cl(), fy="2025-26", filename="Dividend_EmuEnergy_Sep2026.pdf")
    assert r.fy_detected == "2025-26" and "wrong_year" not in r.flags


def test_receipt_dates_dd_mm_yyyy():
    assert classify("SHOP\nDate21/02/2026\nTOTAL $5.00", client=cl(), fy="2025-26").fy_detected == "2025-26"


def test_no_date_is_unknown_not_wrong():
    r = classify("WFH diary\n6hrs/wk", client=cl(), fy="2025-26")
    assert r.fy_detected is None and "wrong_year" not in r.flags


def test_other_persons_document_flagged():
    r = classify(doc("Northside State School (fictional employer)", "Income Statement - 1 July 2025 - 30 June 2026\nEmployee: Noah Morgan"),
                 client=cl("Daniel Dubois"), fy="2025-26")
    assert "other_person" in r.flags and r.needs_human and r.name_on_doc == "Noah Morgan"


def test_own_name_with_apostrophe_not_flagged():
    r = classify(doc("Quantum (fictional)", "Tax Depreciation Schedule\nOwner: Liam O'Brien"), client=cl("Liam OBrien", "Liam O'Brien"), fy="2025-26")
    assert "other_person" not in r.flags


def test_business_name_label_is_not_a_person():
    r = classify(doc("Grainline Carpentry", "Income summary 2025-26\nBusiness: Grainline Carpentry\nTotal sales $1"), client=cl("Yasmin Haddad"), fy="2025-26")
    assert "other_person" not in r.flags


@pytest.mark.parametrize("body,flag", [
    ("End of Financial Year Statement 2025-26 (page 1 of 2)\nOwner: Farhan Cooper\nRent received $1", "incomplete"),
    ("Sell Confirmation\nAccount: Farhan Cooper\nTrade date: 1 February 2026\nNote: purchase contract note NOT included", "missing_purchase_record"),
    ("Transaction report 1 July 2025 - 30 June 2026\nCustomer: Farhan Cooper\nDisposals $1\nWallet transfers from other exchanges: not shown", "incomplete_history"),
])
def test_known_gaps_flagged(body, flag):
    r = classify(doc("X Co (fictional)", body), client=cl(), fy="2025-26")
    assert flag in r.flags and r.needs_human


def test_rental_with_all_pages_not_incomplete():
    r = classify(doc("Bayside (fictional)", "End of Financial Year Statement 2025-26 (page 1 of 2)\nOwner: Farhan Cooper\nRent received $1"),
                 client=cl(), fy="2025-26", pages=2)
    assert "incomplete" not in r.flags


def test_receipt_without_total_is_incomplete():
    r = classify("SHOP (fictional)\nDate 21/02/2026\nDrill set $289.00", client=cl(), fy="2025-26")
    assert r.doc_type == "receipts" and "incomplete" in r.flags


def test_issuer_for_filename():
    r = classify(doc("Southern Star Bank (fictional)", "Interest Summary 1 July 2025 - 30 June 2026\nInterest earned $1"),
                 client=cl(), fy="2025-26")
    assert r.issuer == "SouthernStarBank"


def test_clean_doc_does_not_need_human():
    r = classify(doc("Southern Star Bank (fictional)", "Interest Summary 1 July 2025 - 30 June 2026\nAccount holder: Farhan Cooper\nInterest earned $1"),
                 client=cl(), fy="2025-26")
    assert not r.flags and not r.needs_human and r.reasons


# ---- whole dataset: content only (filename withheld), expected type from the dataset's own file names ----
STEM_TYPE = [("Spouse_IncomeStatement", "income_statement"), ("IncomeStatement", "income_statement"),
             ("PrivateHealth", "private_health"), ("_Interest_", "bank_interest"), ("LoanInterest", "loan_interest"),
             ("Dividend", "dividends"), ("ContractNote", "share_trades"), ("ETF_AMIT", "managed_fund"),
             ("Crypto", "crypto"), ("Rental_EOFY", "rental"), ("Depreciation", "depreciation"),
             ("Donation", "donations"), ("Receipt_", "receipts"), ("Logbook", "logbook"), ("WFH", "wfh_log"),
             ("Sales_summary", "business_income"), ("SupplierInvoice", "supplier_invoice"),
             ("BankExport", "bank_export"), ("IMG_", "other")]


def test_dataset_accuracy_content_only():
    from hartley.clients import load_clients
    from hartley.extract import extract
    from hartley.mail import Attachment
    clients = {c.ref: c for c in load_clients(DATA)}
    total = right = 0
    wrong = []
    for f in sorted(glob.glob(str(DATA / "clients/*/received_2025-26/*"))):
        exp = next(t for s, t in STEM_TYPE if s in Path(f).name)
        data = Path(f).read_bytes()
        x = extract(Attachment(Path(f).name, "", hashlib.sha256(data).hexdigest(), len(data), data))
        ref = re.search(r"C-\d{4}", f).group(0)
        r = classify(x.text, client=clients[ref], fy="2025-26", pages=x.quality.get("pages", 1))
        total += 1
        if r.doc_type == exp:
            right += 1
        else:
            wrong.append((Path(f).name, r.doc_type))
    assert right == total, wrong


def test_business_expense_summary_is_its_own_type():
    r = classify(doc("Self-prepared (client)", "Expense summary 2025-26\nBusiness: Grainline Carpentry\nTotal expenses $12,000.00"),
                 client=cl("Yasmin Haddad"), fy="2025-26")
    assert r.doc_type == "business_expenses"
    from hartley.filing import build_name
    assert "_BusinessExpenses_" in build_name("C-0048", "2025-26", "business_expenses", "X", ".pdf")


def test_income_summary_still_business_income():
    r = classify(doc("Grainline Carpentry", "Income summary 2025-26\nTotal sales (incl GST) $1"), client=cl("Yasmin Haddad"), fy="2025-26")
    assert r.doc_type == "business_income"
