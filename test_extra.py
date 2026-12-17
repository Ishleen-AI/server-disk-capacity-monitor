import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

import alerts as A


def point(day, host="h", used="100", total="1000", inode="10"):
    year, month, day_number = map(int, day.split("-"))
    return A.MetricPoint(
        date(year, month, day_number), host, Decimal(used),
        Decimal(total), Decimal(inode),
    )


def rule(**kwargs):
    kwargs.setdefault("rule_id", "1")
    kwargs.setdefault("host", "h")
    return A.RuleConfig(**kwargs)


def fire_dates(rule_config, rows):
    return [
        alert.date.isoformat()
        for alert in A.evaluate({"h": rows}, [rule_config])
    ]


class ExtraTests(unittest.TestCase):
    def test_output_columns_never_glue(self):
        events = [
            A.AlertEvent(date(2026, 9, 1), "disk-util", "long-hostname-prod-0001", "x"),
            A.AlertEvent(date(2026, 9, 1), "1234", "db", "y"),
        ]
        lines = A.format_alerts(events)
        for line in lines:
            self.assertGreaterEqual(line.count("  "), 2)
            self.assertIn("  ", line)
        self.assertEqual(A.format_alerts([]), [])

    def test_growth_streak_resets_on_missing_day(self):
        growth = rule(
            rule_type="daily_growth_gb",
            min_delta_gb=Decimal("40"),
            streak_days=2,
        )
        gap = [
            point("2026-09-01", used="100"),
            point("2026-09-02", used="150"),
            point("2026-09-04", used="200"),
        ]
        self.assertEqual(fire_dates(growth, gap), [])

        consecutive = [
            point("2026-09-01", used="100"),
            point("2026-09-02", used="150"),
            point("2026-09-03", used="200"),
        ]
        self.assertEqual(fire_dates(growth, consecutive), ["2026-09-03"])

    def test_days_to_full_divides_gap_by_elapsed_days(self):
        growth = rule(
            rule_type="days_to_full",
            lookback_days=1,
            max_days_left=Decimal("5"),
        )
        rows = [
            point("2026-09-01", used="100", total="1000"),
            point("2026-09-04", used="400", total="1000"),
        ]
        self.assertEqual(fire_dates(growth, rows), [])

    def test_days_to_full_rearms_after_recovery(self):
        growth = rule(
            rule_type="days_to_full",
            lookback_days=1,
            max_days_left=Decimal("5"),
        )
        rows = [
            point("2026-09-01", used="100", total="1000"),
            point("2026-09-02", used="600", total="1000"),
            point("2026-09-03", used="600", total="1000"),
            point("2026-09-04", used="700", total="1000"),
        ]
        self.assertEqual(
            fire_dates(growth, rows),
            ["2026-09-02", "2026-09-04"],
        )

    def test_over_capacity_days_to_full(self):
        growth = rule(
            rule_type="days_to_full",
            lookback_days=1,
            max_days_left=Decimal("5"),
        )
        rows = [
            point("2026-09-01", used="900", total="1000"),
            point("2026-09-02", used="1010", total="1000"),
        ]
        self.assertEqual(fire_dates(growth, rows), ["2026-09-02"])

    def test_same_day_alerts_sort_by_rule_id_before_host(self):
        events = [
            A.AlertEvent(date(2026, 9, 1), "2", "a-host", "d"),
            A.AlertEvent(date(2026, 9, 1), "1", "z-host", "d"),
        ]
        first = A.format_alerts(events)[0].split()
        self.assertEqual(first[1], "1")

        numeric_events = [
            A.AlertEvent(date(2026, 9, 1), "10", "a-host", "d"),
            A.AlertEvent(date(2026, 9, 1), "2", "z-host", "d"),
        ]
        lines = A.format_alerts(numeric_events)
        self.assertEqual(lines[0].split()[1], "2")
        self.assertEqual(lines[1].split()[1], "10")

    def test_shipped_files_end_to_end(self):
        project = Path(A.__file__).parent
        process = subprocess.run(
            [sys.executable, str(project / "alerts.py"),
             str(project / "disk_usage.csv"), str(project / "rules.json")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(process.returncode, 0)
        lines = process.stdout.strip().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("utilization_pct >= 85%", lines[0])
        self.assertIn("daily_growth_gb >= 40GB (2d)", lines[1])
        self.assertIn("days_to_full <= 5d (4d)", lines[2])
        self.assertIn("inode_divergence >= 25%", lines[3])

    def test_cli_exit_codes_and_host_warning(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            csv_path = temp_path / "usage.csv"
            csv_path.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "2026-09-01,host-a,85,100,20\n",
                encoding="utf-8",
            )
            bad_rules = temp_path / "bad.json"
            bad_rules.write_text(json.dumps([
                {"id": "1", "host": "host-a", "type": "unknown"}
            ]), encoding="utf-8")
            process = subprocess.run(
                [sys.executable, str(Path(A.__file__)),
                 str(csv_path), str(bad_rules)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(process.returncode, 2)

            missing_host = temp_path / "missing.json"
            missing_host.write_text(json.dumps([
                {"id": "1", "host": "typo-host", "type": "utilization_pct",
                 "threshold_pct": 85, "hysteresis_pct": 3}
            ]), encoding="utf-8")
            process = subprocess.run(
                [sys.executable, str(Path(A.__file__)),
                 str(csv_path), str(missing_host)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(process.returncode, 0)
            self.assertIn("not found in CSV", process.stderr)

            integer_id = temp_path / "integer-id.json"
            integer_id.write_text(json.dumps([
                {"id": 1234, "host": "host-a", "type": "utilization_pct",
                 "threshold_pct": 85, "hysteresis_pct": 3}
            ]), encoding="utf-8")
            process = subprocess.run(
                [sys.executable, str(Path(A.__file__)),
                 str(csv_path), str(integer_id)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(process.returncode, 0)
            self.assertIn("1234", process.stdout)

            missing_file = subprocess.run(
                [sys.executable, str(Path(A.__file__)),
                 str(temp_path / "absent.csv"), str(missing_host)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(missing_file.returncode, 2)


if __name__ == "__main__":
    unittest.main()
