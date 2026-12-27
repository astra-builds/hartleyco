# Running the intake (operations)

## Schedule (three jobs)
| Job | How often | Command |
|---|---|---|
| Process new emails | every 5 minutes | `uv run python -m hartley.cli run --source gmail --out output/live` |
| Watchdog | every 5 minutes | `uv run python -m hartley.cli health --out output/live` |
| Daily summary | 5:30 pm weekdays | `uv run python -m hartley.cli daily-summary --out output/live` |

Example crontab (run `crontab -e` on the machine that runs the pilot):
```
*/5 * * * *  cd ~/Desktop/Hartley_\&_Co && uv run python -m hartley.cli run --source gmail --out output/live >> ~/.local/state/hartley/run.log 2>&1
*/5 * * * *  cd ~/Desktop/Hartley_\&_Co && uv run python -m hartley.cli health --out output/live >> ~/.local/state/hartley/run.log 2>&1
30 17 * * 1-5 cd ~/Desktop/Hartley_\&_Co && uv run python -m hartley.cli daily-summary --out output/live
```
`alert_to` must be set in `config.toml` or `run`/`health` refuse to start (we never guess who gets alerts).

## Where things live
- Client files, parked items, audit log: `output/live/` (redacted copies only).
- Runner state and alerts: `~/.local/state/hartley/` (deliberately separate, so an alert can still be raised when client storage fails). In the pilot, alerts and the daily summary are written as emails into `~/.local/state/hartley/alerts/`; with Gmail send permission they will be emailed.

## What happens when something breaks
| Problem | What the system does | What a person sees |
|---|---|---|
| Inbox unreachable (internet, Gmail sign-in) | Retries 3 times with growing waits, then stops the run. Emails stay in the inbox. | "Cannot reach the email inbox" alert at once (within the 5-minute cycle), repeated hourly while it lasts |
| Client folder cannot be written (disk, share, full) | Writes nothing partial (temp file, verify, then move), stops the run | "Cannot save files" alert at once |
| Unexpected error on one email | Stops so nothing is half-filed; retries next run | "An email could not be processed" alert |
| The runner itself stops (PC off, crash) | Watchdog notices no successful run for 15 minutes | "The system has not completed a run for N minutes" alert |
| Back to working | Processes everything that waited, exactly once | "Back to normal" note |

Proven by tests (`tests/test_reliability.py`): cutting the inbox and making storage read-only mid-run both alert immediately, leave no temp or unlogged files, and a re-run produces exactly the same filed set as an uninterrupted run.

## Rolling back
`uv run python -m hartley.cli undo <run_id> --out output/live` moves everything that run filed or parked into `output/live/_undone/<run_id>/` and records it in the audit log. Nothing is deleted; the mailbox is never touched. Run ids are in the audit log.
