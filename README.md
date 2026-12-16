# Server Disk Capacity Monitor

## Run
Requires Python 3.10+; no third-party packages.

```bash
python alerts.py disk_usage.csv rules.json
python alerts.py disk_usage.csv rules.json --strict --explain
python -m unittest discover -v
```

`--strict` rejects the first malformed CSV row; otherwise rows are skipped with warnings and a skipped-row summary. UTF-8 BOM and UTF-16 are detected; Latin-1 is the fallback, so a mislabelled file can produce garbled names rather than a decode failure. Headers are trimmed/lowercased. Latest conflicting `(date, host)` values win and warn. Missing dates, non-finite/oversized decimals, negative usage, and zero/non-positive totals are rejected; over-capacity usage is accepted. Inode values outside 0-100 warn but do not discard good disk data; strict mode rejects them, and non-strict inode rules ignore out-of-range samples while preserving the previous valid state. JSON rules must be arrays with unique IDs and required fields. Hosts are case-folded for matching but preserve CSV spelling in output. Missing hosts warn; wildcard `"*"` applies a rule to every host.

## Design
Immutable slotted dataclasses hold typed rows, rules, and alerts. Rows are grouped in O(N), sorted per host in O(K log K), and each rule is evaluated in one chronological pass. Rule ID sorting is numeric for digit-only IDs, then lexical, with host as a tie-breaker.

Output uses space-aligned columns, for example `2026-09-03  1   db-prod-01       utilization_pct >= 85%`. Utilization is an `ARMED -> TRIGGERED -> ARMED` FSM. Daily growth resets on a missing calendar day. Days-to-full keeps normalized transition growth across gaps and re-arms after recovery. Inode divergence compares against the immediately previous valid row; an out-of-range reading is ignored and preserves state. The first row does not fire because no prior state exists.

## Prompt and Critical Thinking
**Prompt used for the first version:** “Act as a Principal AI/ML Systems Engineer preparing a production-grade, zero-bloat CLI tool for a technical evaluation at Wissen Technology.” That master prompt requested a standard-library CLI, four rule engines, tests, and a README, plus the optional `--strict` and `--explain` flags. I added those flags as robustness/debug aids, not as options named in the PDF brief. Later review feedback led to exact decimal arithmetic, preserving over-capacity rows, and correcting calendar-gap behavior.

**Hand verification:** rule 1: 865/1000=86.5% on Sep 3. Rule 2: Sep 3 to Sep 4 adds 80GB, starting the streak; Sep 4 to Sep 5 adds 40GB, reaching two days on Sep 5. Rule 3: the last four changes are 75, -25, 0, and 140 GB, averaging (190/4)=47.5 GB/day; 20GB remaining gives about 20/47.5=0.42 days on Sep 6. Rule 4: 95 - 350/500*100=25 on Sep 8. Tests and shipped CSV/JSON use `python -m unittest discover -v` and `python alerts.py disk_usage.csv rules.json`.
