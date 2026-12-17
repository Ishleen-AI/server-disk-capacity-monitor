#!/usr/bin/env python3
"""Server disk capacity monitor; standard library only."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional


@dataclass(frozen=True, slots=True)
class MetricPoint:
    date: date
    host: str
    used_gb: Decimal
    total_gb: Decimal
    inode_pct: Decimal

    def __post_init__(self) -> None:
        for name in ("used_gb", "total_gb", "inode_pct"):
            object.__setattr__(self, name, Decimal(str(getattr(self, name))))


@dataclass(frozen=True, slots=True)
class RuleConfig:
    rule_id: str
    host: str
    rule_type: str
    threshold_pct: Optional[Decimal] = None
    hysteresis_pct: Optional[Decimal] = None
    min_delta_gb: Optional[Decimal] = None
    streak_days: Optional[int] = None
    lookback_days: Optional[int] = None
    max_days_left: Optional[Decimal] = None
    min_gap_pct: Optional[Decimal] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "host", normalize_host(self.host) if self.host != "*" else "*")
        for name in ("threshold_pct", "hysteresis_pct", "min_delta_gb",
                     "max_days_left", "min_gap_pct"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, Decimal(str(value)))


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


def decimal_number(value: object, name: str, strict: bool, context: str) -> Optional[Decimal]:
    try:
        number = Decimal(str(value).strip())
        if not number.is_finite():
            raise InvalidOperation
        if abs(number.adjusted()) > 100000:
            raise InvalidOperation
        return number
    except (DecimalException, InvalidOperation, TypeError, ValueError):
        warn(f"{context}: invalid {name} {value!r}", strict)
        return None


def format_decimal(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(value.quantize(Decimal("1")))
    return format(value.normalize(), "f").rstrip("0").rstrip(".")


def normalize_host(host: str) -> str:
    return host.strip().casefold()


def warn(message: str, strict: bool) -> None:
    if strict:
        raise DirtyDataError(message)
    print(f"warning: {message}", file=sys.stderr)


def decode_csv(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise DirtyDataError(f"cannot decode CSV as UTF-16: {exc}") from exc
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        if b"\x00" in data[:4096]:
            if len(data) >= 4:
                even_nulls = data[1::2].count(0)
                odd_nulls = data[0::2].count(0)
                encoding = "utf-16-le" if even_nulls >= odd_nulls else "utf-16-be"
            else:
                encoding = "utf-16-le"
            try:
                return data.decode(encoding)
            except UnicodeDecodeError as exc:
                raise DirtyDataError(f"cannot decode CSV: {exc}") from exc
        try:
            return data.decode("latin-1")
        except UnicodeDecodeError as exc:
            raise DirtyDataError(f"cannot decode CSV: {exc}") from exc


def load_csv(path: Path, strict: bool = False) -> dict[str, list[MetricPoint]]:
    """Load and validate rows, keeping the latest duplicate row."""
    grouped: dict[str, dict[date, MetricPoint]] = {}
    rows_seen = 0
    valid_rows = 0
    text = decode_csv(path)
    with io.StringIO(text, newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is not None:
            reader.fieldnames = [name.strip().lower() for name in reader.fieldnames]
        required = {"date", "host", "used_gb", "total_gb", "inode_pct"}
        if reader.fieldnames is None or not required.issubset(set(reader.fieldnames)):
            raise DirtyDataError("CSV missing required columns: date,host,used_gb,total_gb,inode_pct")
        for line, row in enumerate(reader, start=2):
            context = f"{path}:{line}"
            try:
                if not any(str(value).strip() for value in row.values() if value is not None):
                    continue
                rows_seen += 1
                raw_date = row.get("date")
                raw_host = row.get("host")
                if raw_date is None or raw_host is None:
                    raise ValueError
                parsed_date = parse_date(raw_date, strict, context)
                display_host = raw_host.strip()
                host_key = normalize_host(display_host)
                if not host_key:
                    warn(f"{context}: missing host", strict)
                    continue
                used = decimal_number(row.get("used_gb", ""), "used_gb", strict, context)
                total = decimal_number(row.get("total_gb", ""), "total_gb", strict, context)
                inode = decimal_number(row.get("inode_pct", ""), "inode_pct", strict, context)
                if parsed_date is None or used is None or total is None or inode is None:
                    continue
                if total <= 0:
                    warn(f"{context}: total_gb must be > 0", strict)
                    continue
                if used < 0:
                    warn(f"{context}: used_gb must be >= 0", strict)
                    continue
                if inode < 0 or inode > 100:
                    warn(f"{context}: inode_pct must be between 0 and 100", strict)
                existing = grouped.setdefault(host_key, {}).get(parsed_date)
                point = MetricPoint(parsed_date, display_host, used, total, inode)
                if existing is not None and existing != point:
                    warn(f"{context}: duplicate {display_host} {parsed_date.isoformat()} "
                         "has conflicting values; keeping latest row", strict)
                grouped[host_key][parsed_date] = point
                valid_rows += 1
            except (TypeError, AttributeError, ValueError) as exc:
                warn(f"{context}: malformed row ({exc})", strict)
    skipped = rows_seen - valid_rows
    if skipped > 0 and not grouped:
        print(f"warning: {skipped} CSV row(s) were skipped; no valid host data remains", file=sys.stderr)
    elif skipped > 0:
        print(f"warning: {skipped} CSV row(s) were skipped", file=sys.stderr)
    return {host: sorted(rows.values(), key=lambda point: point.date) for host, rows in grouped.items()}


def number(obj: dict, key: str) -> Decimal:
    if key not in obj:
        raise DirtyDataError(f"rule is missing field {key}")
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DirtyDataError(f"rule field {key} must be numeric")
    try:
        value_decimal = Decimal(str(value))
    except DecimalException as exc:
        raise DirtyDataError(f"rule field {key} must be numeric") from exc
    if not value_decimal.is_finite() or abs(value_decimal.adjusted()) > 100000:
        raise DirtyDataError(f"rule field {key} must be finite and within supported range")
    return value_decimal


def load_rules(path: Path) -> list[RuleConfig]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise DirtyDataError("rules JSON must contain a JSON array")
    rules: list[RuleConfig] = []
    seen_ids: set[str] = set()
    for index, obj in enumerate(data, start=1):
        if not isinstance(obj, dict) or not all(k in obj for k in ("id", "host", "type")):
            raise DirtyDataError(f"rule {index} needs id, host, and type")
        rule_id = str(obj["id"]).strip()
        if not rule_id:
            raise DirtyDataError(f"rule {index} has an empty id")
        if rule_id in seen_ids:
            raise DirtyDataError(f"duplicate rule id: {rule_id}")
        seen_ids.add(rule_id)
        kind = str(obj["type"]).strip()
        kwargs: dict[str, object] = {}
        if kind == "utilization_pct":
            threshold = number(obj, "threshold_pct")
            hysteresis = number(obj, "hysteresis_pct")
            if threshold < 0 or threshold > 100:
                raise DirtyDataError("threshold_pct must be between 0 and 100")
            if hysteresis < 0:
                raise DirtyDataError("hysteresis_pct must be >= 0")
            kwargs.update(threshold_pct=threshold, hysteresis_pct=hysteresis)
        elif kind == "daily_growth_gb":
            streak = obj.get("streak_days")
            if isinstance(streak, bool) or not isinstance(streak, int) or streak < 1:
                raise DirtyDataError("streak_days must be a positive integer")
            min_delta = number(obj, "min_delta_gb")
            if min_delta < 0:
                raise DirtyDataError("min_delta_gb must be >= 0")
            kwargs.update(min_delta_gb=min_delta, streak_days=streak)
        elif kind == "days_to_full":
            lookback = obj.get("lookback_days")
            if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 1:
                raise DirtyDataError("lookback_days must be a positive integer")
            max_days = number(obj, "max_days_left")
            if max_days < 0:
                raise DirtyDataError("max_days_left must be >= 0")
            kwargs.update(lookback_days=lookback, max_days_left=max_days)
        elif kind == "inode_divergence":
            min_gap = number(obj, "min_gap_pct")
            if min_gap < 0 or min_gap > 100:
                raise DirtyDataError("min_gap_pct must be between 0 and 100")
            kwargs.update(min_gap_pct=min_gap)
        else:
            raise DirtyDataError(f"unknown rule type: {kind}")
        host = "*" if str(obj["host"]).strip() == "*" else normalize_host(str(obj["host"]))
        rules.append(RuleConfig(rule_id, host, kind, **kwargs))
    return rules


class UtilizationEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.armed = True

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        threshold = self.rule.threshold_pct
        hysteresis = self.rule.hysteresis_pct
        pct = point.used_gb * Decimal("100") / point.total_gb
        at_threshold = point.used_gb * Decimal("100") >= threshold * point.total_gb
        below_hysteresis = point.used_gb * Decimal("100") < (threshold - hysteresis) * point.total_gb
        alert = None
        if self.armed and at_threshold:
            self.armed = False
            alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                               f"utilization_pct >= {format_decimal(threshold)}%")
            if explain:
                print(f"{point.date} {point.host} rule {self.rule.rule_id}: util={pct}% "
                      "ARMED -> TRIGGERED", file=sys.stderr)
        elif not self.armed and below_hysteresis:
            self.armed = True
            if explain:
                print(f"{point.date} {point.host} rule {self.rule.rule_id}: util={pct}% "
                      "TRIGGERED -> ARMED", file=sys.stderr)
        elif explain:
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: util={pct}% "
                  f"state={'ARMED' if self.armed else 'TRIGGERED'}",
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
            self.streak = self.streak + 1 if delta >= self.rule.min_delta_gb else 0
        target = int(self.rule.streak_days)
        alert = None
        if self.streak == target:
            alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                               f"daily_growth_gb >= {format_decimal(self.rule.min_delta_gb)}GB ({target}d)")
        if explain:
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                  f"daily_growth_gb streak={self.streak}", file=sys.stderr)
        return alert


class DaysToFullEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.window: deque[Decimal] = deque(maxlen=int(rule.lookback_days))
        self.window_sum = Decimal("0")
        self.is_active = False

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        if previous is not None:
            elapsed_days = (point.date - previous.date).days
            if elapsed_days > 0:
                if len(self.window) == self.window.maxlen:
                    self.window_sum -= self.window[0]
                normalized_delta = (point.used_gb - previous.used_gb) / Decimal(elapsed_days)
                self.window.append(normalized_delta)
                self.window_sum += normalized_delta
        else:
            self.window.clear()
            self.window_sum = Decimal("0")
        alert = None
        avg = self.window_sum / len(self.window) if self.window else Decimal("0")
        active = False
        est: Optional[Decimal] = None
        lookback = int(self.rule.lookback_days)
        if len(self.window) == lookback and avg > 0:
            remaining = point.total_gb - point.used_gb
            est = remaining / avg
            active = est <= self.rule.max_days_left
            if active and not self.is_active:
                alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                                   f"days_to_full <= {format_decimal(self.rule.max_days_left)}d ({lookback}d)")
        self.is_active = active
        if explain:
            estimate = "n/a" if est is None else str(est)
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                  f"avg_growth={avg}GB/d est_days={estimate}",
                  file=sys.stderr)
        return alert


class InodeEvaluator:
    def __init__(self, rule: RuleConfig) -> None:
        self.rule = rule
        self.was_above: Optional[bool] = None

    def evaluate(self, point: MetricPoint, previous: Optional[MetricPoint],
                 explain: bool) -> Optional[AlertEvent]:
        threshold = self.rule.min_gap_pct
        if point.inode_pct < 0 or point.inode_pct > 100:
            if explain:
                print(f"{point.date} {point.host} rule {self.rule.rule_id}: "
                      "inode_pct out of range; rule skipped", file=sys.stderr)
            return None
        gap_numerator = point.inode_pct * point.total_gb - point.used_gb * Decimal("100")
        above = gap_numerator >= threshold * point.total_gb
        gap = gap_numerator / point.total_gb
        alert = None
        if above and self.was_above is False:
            alert = AlertEvent(point.date, self.rule.rule_id, point.host,
                               f"inode_divergence >= {format_decimal(threshold)}%")
        self.was_above = above
        if explain:
            print(f"{point.date} {point.host} rule {self.rule.rule_id}: gap={gap}% "
                  f"was_above={above}",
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
    known_hosts = set(series)
    for rule in rules:
        if rule.host != "*" and rule.host not in known_hosts:
            print(f"warning: rule {rule.rule_id} host {rule.host!r} not found in CSV",
                  file=sys.stderr)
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
    ordered = sorted(alerts, key=lambda a: (
        a.date, rule_sort_key(a.rule_id), a.host
    ))
    if not ordered:
        return []
    id_width = max(len(a.rule_id) for a in ordered)
    host_width = max(len(a.host) for a in ordered)
    return [
        f"{a.date.isoformat()}  {a.rule_id:<{id_width}}  "
        f"{a.host:<{host_width}}  {a.detail}"
        for a in ordered
    ]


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
