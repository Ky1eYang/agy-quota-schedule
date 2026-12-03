---
name: quota-status
description: Inspect the cached 5-hour Antigravity quota snapshot and QuotaGate session state, or reset a stuck guard state.
---

Inspect `~/.cache/agy-quota-gate/quota_snapshot.json` and the session state files in `~/.cache/agy-quota-gate/sessions/`.
Report:
1. Active 5-hour quota bucket (`gemini-5h` or `3p-5h`), remaining percentage, and `reset_time`.
2. Current conversation guard phase (`idle`, `awaiting_schedule`, or `scheduled`).
If the user asks to reset the guard state, remove only the current conversation's state file under `~/.cache/agy-quota-gate/sessions/`.
