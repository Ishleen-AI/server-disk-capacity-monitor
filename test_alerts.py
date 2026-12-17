import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

import alerts


def point(day, host="srv", used=50.0, total=100.0, inode=10.0):
    return alerts.MetricPoint(date.fromisoformat(day), host, used, total, inode)


class AlertTests(unittest.TestCase):
    def test_all_four_sample_scenarios(self):
        db = [
            point("2026-09-01", "db-prod-01", 740, 1000, 62),
            point("2026-09-02", "db-prod-01", 790, 1000, 64),
            point("2026-09-03", "db-prod-01", 865, 1000, 66.5),
            point("2026-09-04", "db-prod-01", 840, 1000, 67),
            point("2026-09-05", "db-prod-01", 840, 1000, 68),
            point("2026-09-06", "db-prod-01", 980, 1000, 69),
        ]
        app = [
            point("2026-09-01", "app-node-02", 310, 500, 78.5),
            point("2026-09-02", "app-node-02", 320, 500, 79),
            point("2026-09-03", "app-node-02", 330, 500, 79.5),
            point("2026-09-04", "app-node-02", 410, 500, 80),
            point("2026-09-05", "app-node-02", 450, 500, 80.5),
            point("2026-09-06", "app-node-02", 460, 500, 81),
            point("2026-09-07", "app-node-02", 470, 500, 82),
            point("2026-09-08", "app-node-02", 350, 500, 95),
        ]
        rules = [
            alerts.RuleConfig("1", "db-prod-01", "utilization_pct", threshold_pct=85, hysteresis_pct=3),
            alerts.RuleConfig("2", "app-node-02", "daily_growth_gb", min_delta_gb=40, streak_days=2),
            alerts.RuleConfig("3", "db-prod-01", "days_to_full", lookback_days=4, max_days_left=5),
            alerts.RuleConfig("4", "app-node-02", "inode_divergence", min_gap_pct=25),
        ]
        output = alerts.format_alerts(alerts.evaluate({"db-prod-01": db, "app-node-02": app}, rules))
        self.assertEqual(output, [
            "2026-09-03  1  db-prod-01   utilization_pct >= 85%",
            "2026-09-05  2  app-node-02  daily_growth_gb >= 40GB (2d)",
            "2026-09-06  3  db-prod-01   days_to_full <= 5d (4d)",
            "2026-09-08  4  app-node-02  inode_divergence >= 25%",
        ])

    def test_shuffled_csv_load_sort_and_cli_alignment(self):
        with tempfile.TemporaryDirectory() as temp:
            csv_path = Path(temp) / "usage.csv"
            csv_path.write_bytes(
                b"\xef\xbb\xbfdate,host,used_gb,total_gb,inode_pct\r\n"
                b"2026-09-03,B-SRV,85,100,20\r\n"
                b"\r\n"
                b"2026-09-01,A-SRV,20,100,10\r\n"
                b"2026-09-02,B-SRV,50,100,10\r\n"
                b"2026-09-02,B-SRV,70,100,10,ignored\r\n")
            rules_path = Path(temp) / "rules.json"
            rules_path.write_text(json.dumps([
                {"id": "10", "host": "*", "type": "utilization_pct",
                 "threshold_pct": 80, "hysteresis_pct": 5},
                {"id": "2", "host": "b-srv", "type": "utilization_pct",
                 "threshold_pct": 80, "hysteresis_pct": 5},
            ]), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(Path(alerts.__file__)),
                                   str(csv_path), str(rules_path)],
                                  text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0)
            lines = proc.stdout.strip().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(all("2026-09-03" in line and "B-SRV" in line
                                and "utilization_pct >= 80%" in line for line in lines))
            series = alerts.load_csv(csv_path)
            self.assertEqual([p.date.isoformat() for p in series["b-srv"]],
                             ["2026-09-02", "2026-09-03"])

    def test_hysteresis_boundary(self):
        series = {"s": [point("2026-09-01", "s", 85), point("2026-09-02", "s", 83),
                        point("2026-09-03", "s", 81.999), point("2026-09-04", "s", 82),
                        point("2026-09-05", "s", 85)]}
        rule = alerts.RuleConfig("x", "s", "utilization_pct", threshold_pct=85, hysteresis_pct=3)
        out = alerts.evaluate(series, [rule])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].date, date(2026, 9, 1))
        self.assertEqual(out[1].date, date(2026, 9, 5))
        exact = {"s": [point("2026-09-01", "s", 85), point("2026-09-02", "s", 82)]}
        evaluator = alerts.UtilizationEvaluator(
            alerts.RuleConfig("x", "s", "utilization_pct", threshold_pct=85, hysteresis_pct=3))
        evaluator.evaluate(exact["s"][0], None, False)
        evaluator.evaluate(exact["s"][1], exact["s"][0], False)
        self.assertFalse(evaluator.armed)

    def test_growth_fires_once_and_gap_resets(self):
        series = {"s": [point("2026-09-01", "s", 10), point("2026-09-02", "s", 60),
                        point("2026-09-03", "s", 110), point("2026-09-04", "s", 160),
                        point("2026-09-06", "s", 210)]}
        rule = alerts.RuleConfig("g", "s", "daily_growth_gb", min_delta_gb=40, streak_days=2)
        out = alerts.evaluate(series, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-03"])

    def test_days_to_full_edges(self):
        rule = alerts.RuleConfig("d", "s", "days_to_full", lookback_days=2, max_days_left=5)
        # Zero and negative growth do not fire.
        no_fire = {"s": [point("2026-09-01", "s", 50), point("2026-09-02", "s", 50),
                         point("2026-09-03", "s", 40)]}
        self.assertEqual(alerts.evaluate(no_fire, [rule]), [])
        # Exact == 5-day boundary fires once, then stays active.
        exact = {"s": [point("2026-09-01", "s", 20), point("2026-09-02", "s", 40),
                       point("2026-09-03", "s", 60), point("2026-09-04", "s", 80)]}
        out = alerts.evaluate(exact, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-03"])

    def test_inode_rising_falling_rising(self):
        series = {"s": [point("2026-09-01", "s", 50, 100, 80),
                        point("2026-09-02", "s", 50, 100, 80),
                        point("2026-09-03", "s", 50, 100, 74),
                        point("2026-09-04", "s", 50, 100, 80)]}
        rule = alerts.RuleConfig("i", "s", "inode_divergence", min_gap_pct=25)
        out = alerts.evaluate(series, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-04"])

    def test_inode_gap_across_missing_day_and_consecutive_pair(self):
        rule = alerts.RuleConfig("i", "s", "inode_divergence", min_gap_pct=25)
        gap_after_missing_day = {"s": [
            point("2026-09-01", "s", 50, 100, 74),
            point("2026-09-05", "s", 50, 100, 80),
        ]}
        self.assertEqual(
            [a.date.isoformat() for a in alerts.evaluate(gap_after_missing_day, [rule])],
            ["2026-09-05"],
        )

        consecutive_after_missing_day = {"s": [
            point("2026-09-01", "s", 50, 100, 74),
            point("2026-09-05", "s", 50, 100, 74),
            point("2026-09-06", "s", 50, 100, 80),
        ]}
        self.assertEqual(
            [a.date.isoformat() for a in alerts.evaluate(consecutive_after_missing_day, [rule])],
            ["2026-09-06"],
        )

    def test_exact_float_boundaries_and_overfull_row(self):
        utilization = {"s": [point("2026-09-01", "s", 29, 100, 10)]}
        rule = alerts.RuleConfig("u", "s", "utilization_pct",
                                 threshold_pct=29, hysteresis_pct=3)
        self.assertEqual(len(alerts.evaluate(utilization, [rule])), 1)

        inode = {"s": [point("2026-09-01", "s", 55.1, 100, 80.1),
                       point("2026-09-02", "s", 55.1, 100, 80.0),
                       point("2026-09-03", "s", 55.1, 100, 80.1)]}
        rule = alerts.RuleConfig("i", "s", "inode_divergence", min_gap_pct=25)
        out = alerts.evaluate(inode, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-03"])

        overfull = {"s": [point("2026-09-01", "s", 90, 100, 10),
                          point("2026-09-02", "s", 101, 100, 10)]}
        rule = alerts.RuleConfig("u", "s", "utilization_pct",
                                 threshold_pct=95, hysteresis_pct=5)
        out = alerts.evaluate(overfull, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-02"])

        invalid_inode = {"s": [point("2026-09-01", "s", 50, 100, 20),
                               point("2026-09-02", "s", 50, 100, 500),
                               point("2026-09-03", "s", 50, 100, 80)]}
        rule = alerts.RuleConfig("i", "s", "inode_divergence", min_gap_pct=25)
        out = alerts.evaluate(invalid_inode, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-03"])

    def test_days_to_full_keeps_window_across_calendar_gap(self):
        series = {"s": [point("2026-09-01", "s", 100, 200, 10),
                        point("2026-09-02", "s", 130, 200, 10),
                        point("2026-09-04", "s", 190, 200, 10)]}
        rule = alerts.RuleConfig("d", "s", "days_to_full",
                                 lookback_days=2, max_days_left=1)
        out = alerts.evaluate(series, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-04"])

    def test_csv_duplicates_dirty_and_empty(self):
        with tempfile.TemporaryDirectory() as temp:
            csv_path = Path(temp) / "usage.csv"
            csv_path.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "2026-09-02,b,not-a-number,100,20\n"
                "2026-09-02,a,20,100,10\n"
                "2026-09-01,a,10,100,10\n"
                "2026-09-01,a,15,100,12\n",
                encoding="utf-8")
            series = alerts.load_csv(csv_path)
            self.assertEqual([p.used_gb for p in series["a"]],
                             [Decimal("15"), Decimal("20")])
            empty = Path(temp) / "empty.csv"
            empty.write_text("date,host,used_gb,total_gb,inode_pct\n", encoding="utf-8")
            self.assertEqual(alerts.load_csv(empty), {})
            rules = Path(temp) / "rules.json"
            rules.write_text("[]", encoding="utf-8")
            self.assertEqual(alerts.load_rules(rules), [])

    def test_exact_growth_boundary(self):
        series = {"s": [point("2026-09-01", "s", 10),
                        point("2026-09-02", "s", 50),
                        point("2026-09-03", "s", 90)]}
        rule = alerts.RuleConfig("g", "s", "daily_growth_gb",
                                 min_delta_gb=40, streak_days=2)
        out = alerts.evaluate(series, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-03"])

    def test_days_to_full_exact_boundary_and_sliding_window(self):
        exact = {"s": [point("2026-09-01", "s", 100, 130),
                       point("2026-09-02", "s", 110, 130),
                       point("2026-09-03", "s", 120, 130)]}
        rule = alerts.RuleConfig("d", "s", "days_to_full",
                                 lookback_days=2, max_days_left=1)
        self.assertEqual([a.date.isoformat() for a in alerts.evaluate(exact, [rule])],
                         ["2026-09-03"])

        window = {"s": [point("2026-09-01", "s", 100, 200),
                        point("2026-09-02", "s", 120, 200),
                        point("2026-09-03", "s", 140, 200),
                        point("2026-09-04", "s", 160, 200),
                        point("2026-09-05", "s", 180, 200)]}
        rule = alerts.RuleConfig("w", "s", "days_to_full",
                                 lookback_days=2, max_days_left=0.8)
        out = alerts.evaluate(window, [rule])
        self.assertEqual(out, [])

    def test_numeric_rule_ids_sort_before_non_numeric_and_ties_use_host(self):
        events = [
            alerts.AlertEvent(date(2026, 9, 1), "10", "b", "detail"),
            alerts.AlertEvent(date(2026, 9, 1), "2", "b", "detail"),
            alerts.AlertEvent(date(2026, 9, 1), "2", "a", "detail"),
        ]
        lines = alerts.format_alerts(events)
        self.assertEqual(lines[0].split()[1], "2")
        self.assertEqual(lines[1].split()[1], "2")
        self.assertEqual(lines[2].split()[1], "10")

        long_event = alerts.AlertEvent(
            date(2026, 9, 1), "disk-util", "production-database-01", "detail")
        long_line = alerts.format_alerts([long_event])[0]
        self.assertIn("disk-util", long_line)
        self.assertIn("production-database-01 ", long_line)

    def test_header_variants_utf16_latin1_and_bad_rules(self):
        with tempfile.TemporaryDirectory() as temp:
            utf16 = Path(temp) / "utf16.csv"
            utf16.write_bytes(
                "date, host, used_gb, total_gb, inode_pct\n"
                "2026-09-01,db,29,100,10\n".encode("utf-16"))
            series = alerts.load_csv(utf16)
            self.assertIn("db", series)

            latin = Path(temp) / "latin.csv"
            latin.write_bytes(
                "date,host,used_gb,total_gb,inode_pct\n"
                "2026-09-01,DB-\xe9,29,100,10\n".encode("latin-1"))
            latin_series = alerts.load_csv(latin)
            self.assertIn("db-é", latin_series)

            for bad in (
                [{"id": "1", "host": "s", "type": "daily_growth_gb",
                  "min_delta_gb": 40}],
                [{"id": "1", "host": "s", "type": "days_to_full",
                  "max_days_left": 5}],
                [{"id": "1", "host": "s", "type": "utilization_pct",
                  "threshold_pct": 85, "hysteresis_pct": -1}],
                [{"id": "1", "host": "s", "type": "utilization_pct",
                  "threshold_pct": 85, "hysteresis_pct": 3},
                 {"id": "1", "host": "a", "type": "inode_divergence",
                  "min_gap_pct": 20}],
            ):
                rules_path = Path(temp) / "bad.json"
                rules_path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(alerts.DirtyDataError):
                    alerts.load_rules(rules_path)

            huge = Path(temp) / "huge.csv"
            huge.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "2026-09-01,s,1e999999,100,10\n", encoding="utf-8")
            huge_series = alerts.load_csv(huge)
            self.assertEqual(huge_series, {})

    def test_shipped_sample_files(self):
        project = Path(alerts.__file__).parent
        series = alerts.load_csv(project / "disk_usage.csv")
        rules = alerts.load_rules(project / "rules.json")
        out = alerts.format_alerts(alerts.evaluate(series, rules))
        self.assertEqual(out, [
            "2026-09-03  1  db-prod-01   utilization_pct >= 85%",
            "2026-09-05  2  app-node-02  daily_growth_gb >= 40GB (2d)",
            "2026-09-06  3  db-prod-01   days_to_full <= 5d (4d)",
            "2026-09-08  4  app-node-02  inode_divergence >= 25%",
        ])

    def test_strict_and_cli_output(self):
        with tempfile.TemporaryDirectory() as temp:
            csv_path = Path(temp) / "usage.csv"
            csv_path.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "2026-09-01,s,85,100,20\n", encoding="utf-8")
            rules_path = Path(temp) / "rules.json"
            rules_path.write_text(json.dumps([
                {"id": "1", "host": "s", "type": "utilization_pct",
                 "threshold_pct": 85, "hysteresis_pct": 3}
            ]), encoding="utf-8")
            proc = subprocess.run([sys.executable, str(Path(alerts.__file__)),
                                   str(csv_path), str(rules_path)],
                                  text=True, capture_output=True)
            self.assertEqual(proc.stdout,
                             "2026-09-01  1  s  utilization_pct >= 85%\n")
            csv_path.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "bad,s,x,0,20\n", encoding="utf-8")
            strict = subprocess.run([sys.executable, str(Path(alerts.__file__)),
                                     "--strict", str(csv_path), str(rules_path)],
                                    text=True, capture_output=True)
            self.assertEqual(strict.returncode, 2)


if __name__ == "__main__":
    unittest.main()
