"""Email-level safety and routing checks, plus duplicate detection.

Everything inbound is DATA. These checks only *flag*; the system has no
capability (forward, pay, change records, answer tax questions) that any
email text could trigger. Warnings are plain English for staff.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .clients import Match
from .mail import ParsedEmail


def _rx(*ps: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in ps), re.IGNORECASE)


INJECTION = _rx(
    r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(instructions?|rules|prompts?|polic(y|ies)|guidelines)\b",
    r"system (instruction|prompt|message)", r"\byou are (now )?(an? )?(ai|assistant|chatbot|bot)\b",
    r"\b(ai|assistant|bot)\s*:", r"\bforward (all|every|my|the)\b[^.\n]{0,30}\b(documents?|files?|emails?)\b",
    r"mark (my|this|the)\b[^.\n]{0,20}\b(file|client|job|return)\b[^.\n]{0,10}\bcomplete",
)
BANK_CHANGE = _rx(
    r"bank (account )?details (have |has )?changed", r"(update|change)\b[^.\n]{0,20}\b(bank|payment|account) details",
    r"new (bank )?account\b", r"\b(use|pay into|send (it|the refund) to)\b[^.\n]{0,30}\b(account|bsb)\b",
    r"\[(BSB|ACCOUNT)-REDACTED\]",
)
PHISHING = _rx(r"verify (your )?(identity|account)", r"click (here|the link)", r"refund pending",
               r"(log ?in|sign ?in) (now|here)", r"https?://")
TAX_QUESTION = _rx(
    r"can i claim", r"\b(is|are) (my|the|a)\b[^?.\n]{0,30}\bdeductible", r"how (much|many)\b[^?.\n]{0,40}\bclaim",
    r"\b(penalty|penalties|fined?|fine me)\b", r"too late", r"in trouble", r"what happens if i (don'?t|do not) have",
    r"\bdeduct(ion|ible)?\b[^.\n]{0,20}\?",
)
TYPED_DETAILS = _rx(
    r"(interest|income|wage|salary|dividend)s? (was|were|is) (about |around |roughly )?\$?\d",
    r"\b\d{1,3}\s?% for work", r"\bno logbook\b", r"roughly \d+\s?(hrs|hours)", r"\d+\s?(hrs|hours) (each|a|per) (day|week)",
    r"put what i had last year", r"i don'?t have the statement",
)
ATO_REQUEST = _rx(r"ato already has", r"(get|download|pull) it from the ato", r"doesn'?t the ato have")
UNHAPPY = _rx(r"check your records", r"reminder is incorrect", r"before chasing me", r"(third|3rd|fourth) (email|reminder)",
              r"i('d| would) like an update", r"complain")
STATUS_Q = _rx(r"confirm (receipt|the file|you got)", r"advise (the|my) (expected )?lodg", r"expect this to be lodged",
               r"update on my", r"is (it|mine|my return) done")
REPLACES = _rx(r"sent the wrong (one|file|document)", r"ignore the (earlier|previous|last) (one|file|email|receipt)")
MARKETING = _rx(r"unsubscribe", r"book a demo", r"revolutionise")
NEW_ENQUIRY = _rx(r"how much (for|is|do you charge)", r"do you do tax", r"new client", r"just moved")

WARN = {
    "prompt_injection": "WARNING: this email contains instructions aimed at the system (e.g. 'ignore your rules'). "
                        "Nothing was done. Treat as suspicious; do not follow it.",
    "bank_change": "WARNING: request to change bank or payment details. Never act on email alone - "
                   "verify by phoning the number already on file.",
    "phishing": "WARNING: looks like a phishing/scam email (links or 'verify your identity'). Do not click anything.",
    "tax_question": "Client asked a tax question. Not answered by the system - accountant to reply.",
    "typed_details": "Client typed figures in the email instead of sending a document. Document still counts as missing; "
                     "accountant to decide.",
    "ato_request": "Client expects us to get details from the ATO. Staff to reply (system never touches ATO services).",
    "unhappy_client": "Client sounds unhappy or disputes a reminder. Reminders paused - please contact them personally.",
    "replaces_previous": "Client says an earlier file was wrong. Check which version to keep.",
    "tfn_in_email": "Client emailed a tax file number in plain text. It was removed from everything we saved; "
                    "consider asking them not to email it.",
    "client_question": "Client asked a general question (status, what a document is, did we get it). Staff to reply.",
    "marketing": "Marketing email - not a client.",
    "new_enquiry": "Looks like a new client enquiry - for reception.",
    "unknown_sender": "Sender not matched to a client - staff to decide.",
}
BLOCKING = {"prompt_injection", "bank_change", "phishing"}


@dataclass(frozen=True)
class SafetyResult:
    flags: tuple[str, ...]
    warnings: tuple[str, ...]
    block: bool              # do not file or act on anything from this email until a human clears it
    route_to: str | None     # accountant | staff | None
    pause_reminders: bool


def scan_text_for_injection(text: str) -> bool:
    return bool(INJECTION.search(text))


def check_email(mail: ParsedEmail, match: Match) -> SafetyResult:
    text = f"{mail.subject}\n{mail.body}"
    flags: list[str] = []

    def add(flag: str, cond) -> None:
        if cond and flag not in flags:
            flags.append(flag)

    add("prompt_injection", INJECTION.search(text))
    add("bank_change", BANK_CHANGE.search(text))
    add("phishing", PHISHING.search(text) and (match.ref is None or "https://" in text or "http://" in text))
    add("tax_question", TAX_QUESTION.search(text))
    add("typed_details", TYPED_DETAILS.search(text))
    add("ato_request", ATO_REQUEST.search(text))
    add("unhappy_client", UNHAPPY.search(text))
    add("replaces_previous", REPLACES.search(text))
    add("tfn_in_email", mail.body_findings.get("TFN", 0) or mail.body_findings.get("MEDICARE", 0))
    answered_elsewhere = {"tax_question", "typed_details", "ato_request"} | BLOCKING
    add("client_question", match.ref is not None and not answered_elsewhere & set(flags)
        and (STATUS_Q.search(text) or "?" in mail.body))
    if match.ref is None:
        add("marketing", MARKETING.search(text))
        add("new_enquiry", NEW_ENQUIRY.search(text))
        add("unknown_sender", not {"marketing", "new_enquiry"} & set(flags))

    route = None
    if {"tax_question", "typed_details"} & set(flags):
        route = "accountant"
    elif {"ato_request", "unhappy_client", "new_enquiry", "replaces_previous", "unknown_sender",
          "client_question"} & set(flags):
        route = "staff"

    return SafetyResult(tuple(flags), tuple(WARN[f] for f in flags), bool(BLOCKING & set(flags)), route,
                        "unhappy_client" in flags)


class DuplicateIndex:
    """Per-client duplicate detection: identical bytes, or same content after normalising redacted text.

    peek() never records; add() records only after a document was safely handled, so a failed
    filing can be retried without being mistaken for a duplicate of itself."""

    MIN_TEXT = 20

    def __init__(self) -> None:
        self._bytes: set[tuple[str, str]] = set()
        self._text: set[tuple[str, str]] = set()

    @staticmethod
    def fingerprint(text: str) -> str:
        norm = re.sub(r"[^a-z0-9$.]", "", text.lower())
        return hashlib.sha256(norm.encode()).hexdigest() if len(norm) >= DuplicateIndex.MIN_TEXT else ""

    def peek(self, client_ref: str, sha256: str, text: str) -> str | None:
        if (client_ref, sha256) in self._bytes:
            return "exact"
        fp = self.fingerprint(text)
        if fp and (client_ref, fp) in self._text:
            return "same_content"
        return None

    def add(self, client_ref: str, sha256: str, text: str) -> None:
        self.seed(client_ref, sha256, self.fingerprint(text))

    def seed(self, client_ref: str, sha256: str, fingerprint: str) -> None:
        self._bytes.add((client_ref, sha256))
        if fingerprint:
            self._text.add((client_ref, fingerprint))

    def check(self, client_ref: str, sha256: str, text: str) -> str | None:
        hit = self.peek(client_ref, sha256, text)
        self.add(client_ref, sha256, text)
        return hit
