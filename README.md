# Server Disk Capacity Monitor

## Run
Requires Python 3.10+; no third-party packages.

```bash
python alerts.py disk_usage.csv rules.json
python alerts.py disk_usage.csv rules.json --strict --explain
python -m unittest discover -v
```

`--strict` rejects the first malformed CSV row. Normally, dirty rows are skipped with a `stderr` warning. Duplicate `(date, host)` rows keep the latest row in file order and conflicting values produce a warning. Missing/invalid dates and invalid non-finite, negative, or zero-total values are rejected; over-capacity usage is accepted. JSON rules are a list and duplicate rule IDs are rejected. Hosts are trimmed and case-folded (so `DB-PROD-01` equals `db-prod-01`). Missing rule hosts produce a warning.

## Design
`MetricPoint`, `RuleConfig`, and `AlertEvent` are immutable, slotted dataclasses. CSV rows are grouped in O(N), each host series is sorted in O(K log K), and every applicable rule is evaluated in a single chronological pass. The per-rule growth windows use bounded `deque` state and a running sum for O(1) average updates. Overall time is O(N + sum(K log K) + N R); space is O(N + R) plus bounded window state.

The utilization FSM is `ARMED -> TRIGGERED -> ARMED` on strict hysteresis drop. Daily growth is a streak edge trigger. Days-to-full and inode divergence track prior active/above state to fire only on transitions. Inode divergence also fires on a first row already above threshold because the initial state is explicitly `was_above=False`.

## Prompt and Critical Thinking
This project used the supplied brief plus the master implementation prompt: standard-library CLI, four FSM rule types, `--strict`/`--explain`, and real-world CSV edge cases. My first implementation had a specific float bug: binary division could represent exact boundaries as `28.999999999999996`, so 29/100 could miss threshold 29. I corrected this by using `Decimal` and cross-multiplication. Another initial mistake was clearing days-to-full on calendar gaps; this now keeps normalized transition growth across gaps, while only daily-growth streaks reset on missing days.
