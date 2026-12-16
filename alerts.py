#!/usr/bin/env python3
"""Server disk capacity monitor; standard library only."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import deque
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable, Optional


@dataclass(frozen=True, slots=True)
class MetricPoint:
    date: date
    host: str
    used_gb: float
    total_gb: float
    inode_pct: float


@dataclass(frozen=True, slots=True)
class RuleConfig:
    rule_id: str
    host: str
    rule_type: str
    threshold_pct: Optional[float] = None
    hysteresis_pct: Optional[float] = None
    min_delta_gb: Optional[float] = None
    streak_days: Optional[int] = None
    lookback_days: Optional[int] = None
    max_days_left: Optional[float] = None
    min_gap_pct: Optional[float] = None


@dataclass(frozen=True, slots=True)
class AlertEvent:
    date: date
    rule_id: str
    host: str
    detail: str


class DirtyDataError(ValueError):
    pass


def parse_date(value: str, strict: bool, context: str) -> Optional[date]:
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
        if parsed.isoformat() != text:
            raise ValueError
        return parsed
    except ValueError:
        warn(f"{context}: invalid date {text!r}; expected YYYY-MM-DD", strict)
        return None


def finite_number(value: str, name: str, strict: bool, context: str) -> Optional[float]:
    try:
        number = float(value.strip())
        if not math.isfinite(number):
            raise ValueError
        return number
    except (TypeError, ValueError):
        warn(f"{context}: invalid {name} {value!r}", strict)
        return None


def warn(message: str, strict: bool) -> None:
    if strict:
        raise DirtyDataError(message)
    print(f"warning: {message}", file=sys.stderr)


def load_csv(path: Path, strict: bool = False) -> dict[str, list[MetricPoint]]:
    """Load and validate rows, keeping the latest duplicate row."""
    grouped: dict[str, dict[date, MetricPoint]] = {}
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"date", "host", "used_gb", "total_gb", "inode_pct"}
        if reader.fieldnames is None or not required.issubset({x.strip() for x in reader.fieldnames}):
            raise DirtyDataError("CSV missing required columns: date,host,used_gb,total_gb,inode_pct")
        for line, row in enumerate(reader, start=2):
            context = f"{path}:{line}"
            try:
                raw_date = row.get("date")
                raw_host = row.get("host")
                if raw_date is None or raw_host is None:
                    raise ValueError
                parsed_date = parse_date(raw_date, strict, context)
                host = raw_host.strip()
                if not host:
                    warn(f"{context}: missing host", strict)
                    continue
                used = finite_number(row.get("used_gb", ""), "used_gb", strict, context)
                total = finite_number(row.get("total_gb", ""), "total_gb", strict, context)
                inode = finite_number(row.get("inode_pct", ""), "inode_pct", strict, context)
                if parsed_date is None or used is None or total is None or inode is None:
                    continue
                if total <= 0:
                    warn(f"{context}: total_gb must be > 0", strict)
                    continue
                if used < 0:
                    warn(f"{context}: used_gb must be >= 0", strict)
                    continue
                if used > total:
                    warn(f"{context}: used_gb exceeds total_gb", strict)
                    continue
                grouped.setdefault(host, {})[parsed_date] = MetricPoint(parsed_date, host, used, total, inode)
            except (TypeError, AttributeError, ValueError) as exc:
                warn(f"{context}: malformed row ({exc})", strict)
    return {host: sorted(rows.values(), key=lambda point: point.date) for host, rows in grouped.items()}


def number(obj: dict, key: str) -> float:
    if key not in obj:
        raise DirtyDataError(f"rule is missing field {key}")
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DirtyDataError(f"rule field {key} must be numeric")
    value = float(value)
    if not math.isfinite(value):
        raise DirtyDataError(f"rule field {key} must be finite")
    return value


def load_rules(path: Path) -> list[RuleConfig]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise DirtyDataError("rules JSON must contain a JSON array")
    rules: list[RuleConfig] = []
    for index, obj in enumerate(data, start=1):
        if not isinstance(obj, dict) or not all(k in obj for k in ("id", "host", "type")):
            raise DirtyDataError(f"rule {index} needs id, host, and type")
        kind = str(obj["type"]).strip()
        kwargs: dict[str, object] = {}
        if kind == "utilization_pct":
            kwargs.update(threshold_pct=number(obj, "threshold_pct"),
                          hysteresis_pct=number(obj, "hysteresis_pct"))
        elif kind == "daily_growth_gb":
            streak = obj["streak_days"]
            if isinstance(streak, bool) or not isinstance(streak, int) or streak < 1:
                raise DirtyDataError("streak_days must be a positive integer")
            kwargs.update(min_delta_gb=number(obj, "min_delta_gb"), streak_days=streak)
        elif kind == "days_to_full":
            lookback = obj["lookback_days"]
            if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 1:
                raise DirtyDataError("lookback_days must be a positive integer")
            kwargs.update(lookback_days=lookback, max_days_left=number(obj, "max_days_left"))
        elif kind == "inode_divergence":
            kwargs.update(min_gap_pct=number(obj, "min_gap_pct"))
        else:
            raise DirtyDataError(f"unknown rule type: {kind}")
        rules.append(RuleConfig(str(obj["id"]).strip(), str(obj["host"]).strip(), kind, **kwargs))
    return rules


class UtilizationEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.armed = True

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        pct = point.used_gb / point.total_gb * 100.0
        threshold = float(self.rule.threshold_pct)
        hysteresis = float(self.rule.hysteresis_pct)
        alert = None
        if self.armed and pct >= threshold:
            self.armed = False
            alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                               f"utilization_pct >= {threshold:g}%")
            if explain:
                print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                      f"util={pct:.6g}%; ARMED -> TRIGGERED", file=sys.stderr)
        elif not self.armed and pct < threshold - hysteresis:
            self.armed = True
            if explain:
                print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                      f"util={pct:.6g}%; TRIGGERED -> ARMED", file=sys.stderr)
        elif explain:
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                  f"util={pct:.6g}%; state={'ARMED' if self.armed else 'TRIGGERED'}",
                  file=sys.stderr)
        return alert


class GrowthEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.streak = 0

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        if previous is None or (point.date - previous.date).days != 1:
            self.streak = 0
        else:
            delta = point.used_gb - previous.used_gb
            self.streak = self.streak + 1 if delta >= float(self.rule.min_delta_gb) else 0
        target = int(self.rule.streak_days)
        alert = None
        if self.streak == target:
            alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                               f"daily_growth_gb >= {float(self.rule.min_delta_gb):g}GB ({target}d)")
        if explain:
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                  f"daily_growth_gb streak={self.streak}", file=sys.stderr)
        return alert


class DaysToFullEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.window: deque[float] = deque(maxlen=int(rule.lookback_days))
        self.window_sum = 0.0
        self.is_active = False

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        if previous is None or (point.date - previous.date).days != 1:
            self.window.clear()
            self.window_sum = 0.0
        else:
            if len(self.window) == self.window.maxlen:
                self.window_sum -= self.window[0]
            self.window.append(point.used_gb - previous.used_gb)
            self.window_sum += point.used_gb - previous.used_gb
        alert = None
        avg = self.window_sum / len(self.window) if self.window else 0.0
        active = False
        est: Optional[float] = None
        lookback = int(self.rule.lookback_days)
        if len(self.window) == lookback and avg > 0:
            remaining = point.total_gb - point.used_gb
            est = remaining / avg
            active = est <= float(self.rule.max_days_left)
            if active and not self.is_active:
                alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                                   f"days_to_full <= {float(self.rule.max_days_left):g}d ({lookback}d)")
        self.is_active = active
        if explain:
            estimate = "n/a" if est is None else f"{est:.6g}"
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                  f"avg_growth={avg:.6g}GB/d est_days={estimate}",
                  file=sys.stderr)
        return alert


class InodeEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.was_above = False

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        disk_pct = point.used_gb / point.total_gb * 100.0
        gap = point.inode_pct - disk_pct
        threshold = float(self.rule.min_gap_pct)
        above = gap >= threshold
        alert = None
        if above and not self.was_above:
            alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                               f"inode_divergence >= {threshold:g}%")
        self.was_above = above
        if explain:
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                  f"gap={gap:.6g}% was_above={above}",
                  file=sys.stderr)
        return alert


EVALUATORS = {
    "utilization_pct": UtilizationEvaluator,
    "daily_growth_gb": GrowthEvaluator,
    "days_to_full": DaysToFullEvaluator,
    "inode_divergence": InodeEvaluator,
}


def evaluate(series: dict[str, list[MetricPoint]], rules: Iterable[RuleConfig],
             explain: bool = False) -> list[AlertEvent]:
    """Evaluate all rules in one chronological pass per host."""
    alerts: list[AlertEvent] = []
    for host, points in series.items():
        applicable = [rule for rule in rules if rule.host == "*" or rule.host == host]
        evaluators = [EVALUATORS[rule.rule_type](rule) for rule in applicable]
        previous: Optional[MetricPoint] = None
        for point in points:
            for evaluator in evaluators:
                alert = evaluator.evaluate(point, previous, explain)
                if alert is not None:
                    alerts.append(alert)
            previous = point
    return alerts


def rule_sort_key(rule_id: str) -> tuple:
    if rule_id.isdigit():
        return (0, int(rule_id), "")
    return (1, 0, rule_id)


def format_alerts(alerts: Iterable[AlertEvent]) -> list[str]:
    ordered = sorted(alerts, key=lambda a: (a.date, rule_sort_key(a.rule_id)))
    return [f"{a.date.isoformat()} | {a.rule_id} | {a.host} | {a.detail}" for a in ordered]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Monitor server disk capacity")
    parser.add_argument("disk_usage_csv", type=Path)
    parser.add_argument("rules_json", type=Path)
    parser.add_argument("--strict", action="store_true",
                        help="fail on the first malformed CSV row")
    parser.add_argument("--explain", action="store_true",
                        help="write rule state and math traces to stderr")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        series = load_csv(args.disk_usage_csv, args.strict)
        rules = load_rules(args.rules_json)
        alerts = evaluate(series, rules, args.explain)
        for line in format_alerts(alerts):
            print(line)
        return 0
    except (OSError, json.JSONDecodeError, DirtyDataError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
