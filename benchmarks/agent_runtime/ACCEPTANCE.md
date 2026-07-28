# Agent Runtime live acceptance

Date: 2026-07-28

Run: `agent-runtime-20260728T140259Z-3f02f5f0`

Elapsed: 177.4 seconds

Model: `opencode_go/deepseek-v4-flash`

Web provider: Tavily

Aggregate result: **PASS**

| Case | Result | Key evidence |
|---|---:|---|
| Local code locator | PASS | `search_code`; no Web or Shell |
| Current public information | PASS | precise `web_search`; no Shell fallback |
| Plan Mode | PASS | immutable `plan`; zero workspace/audit changes |
| Independent edits | PASS | two edits overlapped; exact `alpha.txt`/`beta.txt` receipts |
| Stale SHA | PASS | exactly one `RESOURCE_CHANGED`; external field preserved |
| Cross-session conflict | PASS | exactly one conflict; bounded recovery |
| Run and read-only Shell concurrency | PASS | Run peak 4; fifth queued; four Shell reads overlapped |
| Mutating Shell exclusion | PASS | elapsed 2.685s / 5.469s; both writes present |
| Stable prefix | PASS | Default/Plan, Web on/off and permission changes kept one prefix and Schema |

PowerShell was dynamically reported as **7.6.3**. Read-only Shell elapsed values were
3.426s, 3.645s, 3.490s, 3.556s and 3.367s. The stable-prefix hash was
`7e4267a733419600ab57ca48cf5793657f1732ae0742fe16c911b5caff747c32`; the tool Schema
hash was `c72317ebab9a675c17b3bea343f901b2656c120173df02744263c323f2e714fa`.

Raw API evidence, the copied database and service logs remain outside the repository under
`%LOCALAPPDATA%\LocalRAG\benchmarks\agent-runtime\agent-runtime-20260728T140259Z-3f02f5f0`.
