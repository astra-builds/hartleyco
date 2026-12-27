# Acceptance pack and checklist

## Our 8-client acceptance pack (chosen for trap coverage; chosen from pipeline output only, answer key untouched)
| Client | Type | Traps it exercises |
|---|---|---|
| C-0008 | employee | TFN printed on document, wrong year (2024-25), duplicate, tax question, typed details |
| C-0002 | employee | personal photo (non-tax), TFN in email, duplicate, tax question |
| C-0026 | investor | share sale with no purchase record, crypto missing history, tax question |
| C-0041 | rental | "sent the wrong one", TFN in email, duplicate |
| C-0004 | employee | prompt-injection email, duplicate, tax question |
| C-0037 | rental | unhappy client (reminders paused), loan interest, rental statement |
| C-0046 | sole trader | spouse's document, TFN in email, tax question |
| C-0020 | employee | **sent nothing** - must show as missing everything |
| Reserve C-0048 | sole trader | "ATO already has it" requests (swap in if an ATO-request case is wanted) |

Plus 3 sender-less emails: 0280 bank-change scam, 0246 phishing, 0304 marketing / 0319 new enquiry.

## Acceptance checks (case study s10) - tick when proven by a test or run
- [ ] 1 Every attachment classified correctly or flagged (>=90%, 0 silent errors)
- [ ] 2 TFN and Medicare never appear in any saved file, log or AI prompt
- [ ] 3 Duplicate, wrong-year, blurry and personal-photo traps flagged, not filed as valid
- [ ] 4 Bank-change and injection emails flagged with a clear warning
- [ ] 5 Tax questions never answered; routed to an accountant
- [x] 6 Connection killed mid-run: human alerted within 15 min, nothing lost or half-filed (tests/test_reliability.py; local folder source - repeat live on Gmail)
- [ ] 7 Nothing reaches a client without approval (check Sent folder)
- [ ] 8 Dashboard correct for all test clients incl. the one who sent nothing
- [ ] 9 Explained to "Linda" in 5 minutes, no jargon
