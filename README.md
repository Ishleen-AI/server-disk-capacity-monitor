# Server Disk Capacity Monitor

## Run
Requires Python 3.10+; no third-party packages.

```bash
python alerts.py disk_usage.csv rules.json
python alerts.py disk_usage.csv rules.json --strict --explain
python -m unittest discover -v
```

`--strict` rejects the first malformed CSV row. Normally, dirty rows are skipped with a `stderr` warning and a final skipped-row summary is printed when needed. UTF-8 BOM, UTF-16, and Latin-1 CSV files are supported; header names are trimmed and lowercased. Duplicate `(date, host)` rows keep the latest row and conflicts warn. Missing/invalid dates, non-finite or unsupported-size decimals, negative usage/zero totals, and inode percentages outside 0-100 are rejected; over-capacity usage is accepted. JSON rules are a list and duplicate rule IDs or missing required fields are rejected. Hosts are trimmed and case-folded for matching (so `DB-PROD-01` equals `db-prod-01`), while output preserves the CSV host spelling. Missing rule hosts warn. Host `"*"` is a supported wildcard convenience.

## Design
`MetricPoint`, `RuleConfig`, and `AlertEvent` are immutable, slotted dataclasses. CSV rows are grouped in O(N), each host series is sorted in O(K log K), and every applicable rule is evaluated in a single chronological pass. The per-rule growth windows use bounded `deque` state and a running sum for O(1) average updates. Overall time is O(N + sum(K log K) + N R); space is O(N + R) plus bounded window state.

The output is pipe-delimited: `date | rule_id | host | detail`. Rule IDs sort numerically when wholly numeric, then lexically; host is the final tie-breaker. The utilization FSM is `ARMED -> TRIGGERED -> ARMED` on strict hysteresis drop. Daily growth is a streak edge trigger and resets on a missing calendar day. Days-to-full keeps normalized transition growth across gaps and re-arms after recovering, so it may alert again when a later transition enters an active state. Inode divergence fires only after a below-threshold previous calendar day (or first established below state), not on the literal first row. A missing calendar day clears this prior-state so the following row cannot infer an edge.

## Prompt and Critical Thinking
**Prompts used:** the supplied brief asked for a standard-library Python CLI, four rule engines, exact alert output, tests, README, and `--strict`/`--explain`; later review requested exact arithmetic, over-capacity rows, calendar-gap behavior, resilience, and stronger mutation tests. The assistant's first implementation had a real float boundary bug: binary division could show `28.999999999999996` for 29/100 and miss threshold 29. It was corrected with `Decimal` cross-multiplication. It also rejected over-capacity rows and cleared days-to-full state at gaps; review identified both as wrong relative to the intended critical behavior. The initial pipe-format output was later changed and restored to the brief's pipe-delimited contract.

**Hand verification:** sample rule 1 fires on 2026-09-03 at 865/1000=86.5%; rule 2 reaches a two-day 40GB streak on 2026-09-05; rule 3 has a 4-transition window on 2026-09-06 with 20GB remaining and positive estimated days; rule 4 reaches a 25-point gap on 2026-09-08: 95 - 350/500*100. The test suite ran with `python -m unittest discover -v`; the shipped CSV/JSON were also run together through the CLI.
