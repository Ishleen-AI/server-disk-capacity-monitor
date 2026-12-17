# Server Disk Capacity Monitor

## Run
Python 3.10+; no third-party packages.

```bash
python alerts.py disk_usage.csv rules.json
python alerts.py disk_usage.csv rules.json --strict --explain
python -m unittest discover -v
```

CSV input is grouped and sorted by host/date. Output is sorted by date, numeric or lexical rule ID, then host. Columns are dynamically padded and separated by two spaces. `--strict` stops on the first bad CSV row; normal mode warns and continues. `--explain` writes rule math to stderr. Invalid JSON, unknown rule types, missing required rule fields, and duplicate rule IDs exit with code 2. Missing hosts warn. `*` is a supported wildcard.

## Rules and edge choices
The utilization rule uses exact decimal cross-multiplication and strict hysteresis. Daily growth requires consecutive calendar days and resets after a gap. Days-to-full requires the full lookback window, divides each transition by elapsed days, and re-arms after recovery; this is a deliberate edge state. Inode divergence compares adjacent recorded valid rows, while a missing day or invalid inode reading does not erase the valid state. The first row cannot fire.

## Data and verification
Headers and hosts are trimmed; hosts are case-folded for matching but preserve their CSV spelling in output. UTF-8 BOM and UTF-16 are detected; Latin-1 is a documented fallback that can produce garbled names. Missing dates, invalid values, negative usage, non-positive totals, and out-of-range inode values are handled with warnings or strict-mode errors.

The shipped sample was checked by hand: 865/1000=86.5%; the growth streak reaches two days on Sep 5; four days-to-full changes average 47.5 GB/day, and 20 GB remaining / 47.5 is about 0.42 days; 95-350/500*100=25 on Sep 8. The suite includes end-to-end and boundary tests.

## Prompts and assistant mistakes
**Main prompt used:** “Act as a Principal AI/ML Systems Engineer preparing a production-grade, zero-bloat CLI tool for a technical evaluation at Wissen Technology.” It requested `alerts.py`, the four rule state machines, standard-library-only code, tests, and README.

**Prompt follow-ups:** after implementation, I asked for exact arithmetic and gap handling, then asked for robustness and missing tests.

**Concrete assistant mistake:** an initial binary-float implementation could evaluate `29/100*100` as `28.999999999999996`, so a 29% threshold missed an exact boundary. The fix uses `Decimal` cross-multiplication. An exact-boundary test guards this, and an invalid-inode test ensures bad readings do not create alerts.
