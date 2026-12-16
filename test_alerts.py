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
            point("2026-09-08", "app-node-02", 480, 500, 125),
        ]
        rules = [
            alerts.RuleConfig("1", "db-prod-01", "utilization_pct", threshold_pct=85, hysteresis_pct=3),
            alerts.RuleConfig("2", "app-node-02", "daily_growth_gb", min_delta_gb=40, streak_days=2),
            alerts.RuleConfig("3", "db-prod-01", "days_to_full", lookback_days=4, max_days_left=5),
            alerts.RuleConfig("4", "app-node-02", "inode_divergence", min_gap_pct=25),
        ]
        output = alerts.format_alerts(alerts.evaluate({"db-prod-01": db, "app-node-02": app}, rules))
        self.assertEqual(output, [
            "2026-09-03  1   db-prod-01      utilization_pct >= 85%",
            "2026-09-05  2   app-node-02     daily_growth_gb >= 40GB (2d)",
            "2026-09-06  3   db-prod-01      days_to_full <= 5d (4d)",
            "2026-09-08  4   app-node-02     inode_divergence >= 25%",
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
            self.assertIn("2026-09-03  10  b-srv", proc.stdout)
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
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-01", "2026-09-04"])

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
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-01", "2026-09-03"])

        overfull = {"s": [point("2026-09-01", "s", 90, 100, 10),
                          point("2026-09-02", "s", 101, 100, 10)]}
        rule = alerts.RuleConfig("u", "s", "utilization_pct",
                                 threshold_pct=95, hysteresis_pct=5)
        out = alerts.evaluate(overfull, [rule])
        self.assertEqual([a.date.isoformat() for a in out], ["2026-09-02"])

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
                             "2026-09-01  1   s               utilization_pct >= 85%\n")
            csv_path.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "bad,s,x,0,20\n", encoding="utf-8")
            strict = subprocess.run([sys.executable, str(Path(alerts.__file__)),
                                     "--strict", str(csv_path), str(rules_path)],
                                    text=True, capture_output=True)
            self.assertEqual(strict.returncode, 2)


if __name__ == "__main__":
    unittest.main()
