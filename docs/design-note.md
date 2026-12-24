# Hartley & Co intake pilot: design note (Week 1)
*Draft for Mehrab. One page. Fictional test data only. Items marked **(confirm)** are assumptions awaiting an answer.*

## What it does
It watches the test inbox, works out which client sent each email, reads every attachment and blacks out sensitive numbers. It then sorts each document by type, checks the year, renames it, files it in the client's folder and ticks it off that client's checklist. Staff see one screen showing who is ready, who is missing what, who hasn't signed, and what needs a person. Reminder emails are drafted automatically. A staff member approves every one before it is sent.

## Tools and where data lives
| Part | Tool | Where data sits |
|---|---|---|
| Inbox (pilot) | Gmail API, test account `hartleyco.demo@gmail.com`. Access starts at read + label. Permission to send is added in week 5 only. | Google (test account only). Real firm = M365; mail layer is swappable. |
| Reading documents | PyMuPDF (PDF text), RapidOCR (photos), standard CSV/Excel/Word readers. All run on our machine, with no cloud. | Local, in memory |
| Redaction | Our own module: pattern rules + PDF true-redaction + black boxes on photos | Local |
| Sorting documents | Rules first. Leftovers go to Claude via AWS Bedrock **Sydney** (redacted text only, no training on data, no tools). Fallback: rules-only. **(confirm)** | AU region |
| Files, checklist, log | Filed copies in client folders. SQLite for status. Append-only audit log. All **redacted only**. | Local encrypted disk for pilot; SharePoint (AU) at go-live **(confirm)** |
| Staff screen | Streamlit page, local network only, no client login | Local |
| Secrets | OS keychain / `~/.config/hartley` (owner-only), never in code or logs | Local |

## How redaction works (the most important part)
1. Each attachment is downloaded **into memory only**. The original is never written to disk.
2. Text is pulled out (PDF text, or OCR for photos), together with the email body.
3. Before anything else touches it, the redactor replaces:
   - TFNs: any 9-digit number in 3-3-3 shape or run together, *even if the checksum fails*
   - Medicare numbers: 10–11 digits
   - BSB and account numbers
   - each replaced with `[TFN-REDACTED]` etc. The real value is never kept anywhere.
4. Copies we save are physically redacted:
   - PDFs: the text is removed, not just covered.
   - Photos: black boxes over the OCR-located digits.
5. **Guard**: every write (file, log, database, AI prompt) passes a final scanner. If anything TFN-shaped survives, the item is stopped and parked for a human, and nothing is saved.
6. Staff are told "client emailed a TFN in plain text", without the number.

## When a step fails
- Every step is retried 3 times, with growing waits.
- If it still fails, the email is labelled **Needs human** and a named person is alerted within 15 minutes. **(confirm who)**
- Filing is all-or-nothing: the file is written to a temp place, checked, and only then moved. Nothing is ever half-filed. Re-running is safe because each email is processed once (tracked by message ID).
- Unreadable documents (blurry, cut off, wrong year, duplicate, not tax-related) are never filed as valid. They go to *Needs human check* with a reason.
- A watchdog checks the inbox and storage connections every 5 minutes. A daily summary goes to staff.
- Rollback: every action is in the audit log with its source. A single command undoes a run's filing. We never delete mail from the inbox.

## Safety rules built in
- It never answers tax questions; they are flagged for an accountant.
- It never sends to a client without approval.
- It never lodges anything or touches the ATO.
- It is read-only toward Xero/XPM.
- Text inside emails or documents is treated as data, never as commands. "Ignore your instructions", "change our bank details" and phishing emails are flagged with a warning. The system has no ability to forward or pay anything.

## Running cost (estimate at 140 emails/day, ~1.5 attachments each)
- Reading, OCR, redaction and rules: **$0** (runs locally).
- AI sorting, assuming ~20% of ~6,300 documents a month need it at ~2k tokens each: about $5–15/month on Bedrock Sydney.
- Gmail/Streamlit: $0.
- Hosting on a small AU cloud VM if not run on an office PC: ~$20–40/month.
- **Total: about $25–55/month**, under the $150 budget.

## Decisions we made (client to confirm at go-live; full list in `docs/decisions.md`)
1. **Year:** 2025-26 for the test data (a setting; documents are also checked by their own dates).
2. **Scope:** employees, investors, rental owners and sole traders. Companies and trusts are out of the pilot.
3. **Cloud AI:** none in the pilot. Everything runs on our machine with fixed rules.
4. **Mailbox:** we never change or delete anything in the inbox. Staff are warned when a client emails a TFN.
5. **Unreadable or risky items:** parked in a "Needs human" folder, never deleted, every filing can be undone.
6. **To confirm with the firm:** who gets failure alerts, where files live for real (SharePoint, Australia), and how "signed" is recorded without DocuSign.
