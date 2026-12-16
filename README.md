# Server Disk Capacity Monitor

## Run
Requires Python 3.10+; no third-party packages.

```bash
python alerts.py disk_usage.csv rules.json
python alerts.py disk_usage.csv rules.json --strict --explain
python -m unittest discover -v
```

`--strict` rejects the first malformed CSV row. Normally, dirty rows are skipped with a `stderr` warning. Duplicate `(date, host)` rows keep the latest row in file order. Missing/invalid dates and invalid non-finite, negative, zero-total, or over-capacity values are rejected. JSON rules are a list. Missing calendar days break streak and sliding-window continuity.

## Design
`MetricPoint`, `RuleConfig`, and `AlertEvent` are immutable, slotted dataclasses. CSV rows are grouped in O(N), each host series is sorted in O(K log K), and every applicable rule is evaluated in a single chronological pass. The per-rule growth windows use bounded `deque` state and a running sum for O(1) average updates. Overall time is O(N + sum(K log K) + N R); space is O(N + R) plus bounded window state.

The utilization FSM is `ARMED -> TRIGGERED -> ARMED` on strict hysteresis drop. Daily growth is a streak edge trigger. Days-to-full and inode divergence track prior active/above state to fire only on transitions.

## Prompt and Critical Thinking
This project was produced with the supplied master prompt: build a standard-library CLI, implement four FSM rule types, add `--strict`/`--explain`, and cover real-world CSV edge cases. Initial drafts commonly made days-to-full level-triggered and could spam every day, used record adjacency instead of calendar-day checks, and ignored duplicate/dirty rows. The implementation fixes these by maintaining `is_active` for days-to-full, requiring exactly one calendar day for transitions, keeping the latest duplicate row, and using strict boundaries (`< threshold-hysteresis`, `<= max_days_left`, `>=` thresholds). Floats are checked with finite values and no epsilon, so documented strict comparisons remain precise and deterministic.
