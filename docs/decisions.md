# Assumptions & Decisions register

The client's questions we could not ask. For each: what we decided, why, and how to change it. Everything here is a setting or a design choice, not a hard-coded guess. **Status "Confirm" = the real client should confirm at go-live.**

| # | Question | Decision (default) | Why | Status | How to change |
|---|---|---|---|---|---|
| 1 | Financial year: case study says 2026-27, data is 2025-26 | `fy = "2025-26"` | All 319 emails and 60 clients are 2025-26 (returns lodged from Jul 2026). The PDF's 2026-27 appears only in its file-name example. Documents are also checked against dates inside them, not the setting alone. | Resolved by evidence | `config.toml: fy` |
| 2 | Which 8 clients are the acceptance pack | We chose 8 (+1 reserve) that cover every trap, see `docs/acceptance.md` | Case study gives counts but not names; choosing for full coverage is a stricter test | Our decision | `docs/acceptance.md` |
| 3 | Sole traders, companies, trusts in scope? | In: employee, investor, rental, sole trader. Out: company, trust (shown as "out of pilot scope") | Case study: "individual tax returns only". Sole traders lodge individual returns. | Resolved by text | `config.toml: in_scope_types` |
| 4 | Who gets failure alerts and the daily summary | Empty by default; the system refuses to run unattended until at least one address is set | A silent failure is the worst outcome. We will not guess a recipient. | **Confirm** | `config.toml: alert_to` |
| 5 | Where do files and logs live | Local folder tree behind a storage interface; SharePoint (AU) adapter later | Pilot uses test data only; storage is swappable without changing logic | **Confirm** | storage adapter |
| 6 | Is cloud AI acceptable (e.g. Claude on Bedrock Sydney)? | No cloud AI in the pilot. Rules + local OCR only. | It already meets 100% of the dataset. Fewer vendors = smaller privacy surface. | Resolved (moot) | `config.toml: llm_enabled` (off) |
| 7 | The raw email with a typed TFN stays in the inbox | We do not alter the mailbox. Staff get a warning and can ask the client not to email it. | Least privilege. Altering client mail needs wider access and a client decision. | **Confirm** | `modify_mailbox` is locked off for the pilot |
| 8 | Rollback and unreadable documents | Park in `NeedsHuman/`; never delete originals from the mailbox; every filing undoable from the audit log | Safest: nothing lost, nothing half-filed | Our decision | `config.toml: park_dir` |
| 9 | Waiting-on-signature source (DocuSign not available) | Derived from sent "ready to sign" emails + a manual "signed" tick on the dashboard | No DocuSign access in the pilot | **Confirm** | dashboard |
| 10 | Dataset-only document kinds (logbook, WFH diary, supplier invoice, sales summary, bank export) | Treated as their own types; mapped to checklist items | Real clients send them; "other" would hide them | Our decision | `src/hartley/classify.py` |

| 11 | How approved reminders leave the building in the pilot | Written to a local outbox folder as email files, not emailed | No send permission yet; gives an inspectable "sent folder" for acceptance check 7 | Our decision | `cli send-reminders --outbox`; Gmail transport later |

**Locked safety rules (cannot be relaxed by any setting):** nothing is sent without staff approval; the mailbox is never modified.
