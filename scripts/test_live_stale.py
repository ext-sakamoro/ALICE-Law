#!/usr/bin/env python3
"""Tests of scripts/live_stale.py: the push / daily split of a stale baseline row and its stale-row line."""
import argparse
import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_stale as ls  # noqa: E402


def report(growth, stale, rows, growth_only):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = ls.report(growth, stale, rows, growth_only)
    return rc, out.getvalue()


class Report(unittest.TestCase):
    def test_growth_is_red_on_both_runs(self):
        self.assertEqual(report(["found: a"], [], [], True)[0], 1)
        self.assertEqual(report(["found: a"], [], [], False)[0], 1)

    def test_stale_is_red_on_the_daily_run_and_a_note_on_a_push_run(self):
        row = ls.stale_row("audit-ignore", "conformance/b.toml", "ALICE-X/ci.yml", 1, 2)
        rc, out = report([], ["stale: x"], [row], False)
        self.assertEqual(rc, 1)
        self.assertIn("stale: x", out)
        self.assertIn(row, out)
        rc, out = report([], ["stale: x"], [row], True)
        self.assertEqual(rc, 0)
        self.assertIn("note (stale, red on the daily run): stale: x", out)
        self.assertIn(row, out)  # (the row is named on every run)

    def test_nothing_is_green(self):
        self.assertEqual(report([], [], [], False), (0, ""))

    def test_the_stale_row_line_reads_back(self):
        line = ls.stale_row("no-panic", "conformance/no-panic-baseline.toml", "repo.ALICE-X.unwrap", 3, 7)
        m = ls.STALE_ROW.match(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.groups(), ("no-panic", "conformance/no-panic-baseline.toml", "repo.ALICE-X.unwrap", "3", "7"))

    def test_a_row_that_is_not_below_its_baseline_or_has_spaces_is_refused(self):
        with self.assertRaises(ValueError):
            ls.stale_row("c", "b.toml", "r", 2, 2)
        with self.assertRaises(ValueError):
            ls.stale_row("c", "b.toml", "a row", 1, 2)

    def test_the_flag(self):
        ap = argparse.ArgumentParser()
        ls.add_argument(ap)
        self.assertTrue(ap.parse_args(["--growth-only"]).growth_only)
        self.assertFalse(ap.parse_args([]).growth_only)


if __name__ == "__main__":
    unittest.main()
