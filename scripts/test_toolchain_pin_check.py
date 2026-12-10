#!/usr/bin/env python3
"""Tests of scripts/toolchain_pin_check.py on workflows of known shape."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import toolchain_pin_check as t  # noqa: E402

SHA = "683b588c487a69d01f6c6ddf40f036ff682cc2c8"
OLD = "686976e191b89faba57d3206551f0f330d8cb249"


def wf(steps: str) -> str:
    return "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-24.04\n    steps:\n" + steps


class Pins(unittest.TestCase):
    def test_a_commit_pin_is_found_even_with_a_toolchain_input(self):
        # the canonical form installs the toolchain with rustup; a master commit plus `with: toolchain:` still pins
        text = wf(f"      - uses: dtolnay/rust-toolchain@{SHA} # master\n        with:\n          toolchain: stable\n")
        found, n = t.findings("ci.yml", text)
        self.assertEqual((len(found), n), (1, 1))
        self.assertIn("ci.yml:7:", found[0])
        self.assertIn(SHA[:12], found[0])

    def test_a_commit_pin_without_inputs_is_found(self):
        self.assertEqual(len(t.findings("ci.yml", wf(f"      - uses: dtolnay/rust-toolchain@{OLD}\n"))[0]), 1)

    def test_each_pinned_step_is_counted(self):
        text = wf(f"      - uses: dtolnay/rust-toolchain@{OLD}\n      - name: x\n        uses: dtolnay/rust-toolchain@{SHA}\n")
        found, n = t.findings("ci.yml", text)
        self.assertEqual((len(found), n), (2, 2))
        self.assertIn("ci.yml:9:", found[1])

    def test_the_rustup_run_step_is_not_a_finding(self):
        text = wf("      - name: Rust toolchain\n        run: rustup toolchain install stable --profile minimal --no-self-update\n")
        self.assertEqual(t.findings("ci.yml", text), ([], 0))

    def test_a_commented_out_pin_is_not_a_step(self):
        text = wf(f"      # - uses: dtolnay/rust-toolchain@{OLD}\n      - run: true\n")
        self.assertEqual(t.findings("ci.yml", text), ([], 0))

    def test_a_quoted_pin_is_found(self):
        self.assertEqual(len(t.findings("ci.yml", wf(f"      - uses: 'dtolnay/rust-toolchain@{OLD}'\n"))[0]), 1)

    def test_a_ref_that_is_not_a_commit_is_not_judged(self):
        text = wf("      - uses: dtolnay/rust-toolchain@stable\n      - uses: dtolnay/rust-toolchain@1.85\n")
        self.assertEqual(t.findings("ci.yml", text), ([], 0))

    def test_another_action_pinned_to_a_commit_is_not_judged(self):
        self.assertEqual(t.findings("ci.yml", wf(f"      - uses: actions/checkout@{SHA}\n")), ([], 0))


class Repo(unittest.TestCase):
    def run_cli(self, files: dict[str, str]) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as d:
            wfd = Path(d) / ".github" / "workflows"
            if files:
                wfd.mkdir(parents=True)
            for name, text in files.items():
                (wfd / name).write_text(text, encoding="utf-8")
            return subprocess.run([sys.executable, str(Path(t.__file__)), "--repo", d], capture_output=True, text=True, encoding="utf-8")

    def test_no_workflow_read_is_exit_2(self):
        self.assertEqual(self.run_cli({}).returncode, 2)

    def test_a_finding_is_exit_1(self):
        r = self.run_cli({"ci.yml": wf(f"      - uses: dtolnay/rust-toolchain@{OLD}\n")})
        self.assertEqual(r.returncode, 1)
        self.assertIn("found: ci.yml:7:", r.stdout)

    def test_clean_workflows_are_exit_0(self):
        r = self.run_cli({"ci.yml": wf("      - run: rustup toolchain install stable --profile minimal\n")})
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("1 workflows read, 0 steps pin", r.stdout)


class Baseline(unittest.TestCase):
    """the live run's ratchet: counts per <repository>/<workflow> may only go down, and a lower count must be written"""

    def setUp(self):
        import toolchain_pin_live as live
        from collections import Counter
        self.live, self.C = live, Counter

    def test_equal_counts_pass(self):
        self.assertEqual(self.live.compare(self.C({"A/ci.yml": 2}), {"A/ci.yml": 2}), [])

    def test_a_new_pin_is_found(self):
        out = self.live.compare(self.C({"A/ci.yml": 3, "B/x.yml": 1}), {"A/ci.yml": 2})
        self.assertEqual([x.split(":")[0] for x in out], ["found", "found"])

    def test_a_fixed_pin_makes_the_row_stale(self):
        out = self.live.compare(self.C({"A/ci.yml": 1}), {"A/ci.yml": 2, "B/x.yml": 1})
        self.assertEqual([x.split(":")[0] for x in out], ["stale", "stale"])

    def test_write_then_load_round_trips_and_drops_zero_rows(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            self.live.write_baseline(p, self.C({"A/ci.yml": 2, "B/x.yml": 0}))
            self.assertEqual(self.live.load_baseline(p), {"A/ci.yml": 2})

    def test_the_committed_baseline_is_well_formed(self):
        rows = self.live.load_baseline(self.live.BASELINE)
        self.assertTrue(rows)
        self.assertEqual(self.live.lint_baseline(self.live.BASELINE), [])

    def test_a_malformed_row_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            p.write_text('[pins]\n"A/ci.yml" = 0\n"no-workflow" = 1\n', encoding="utf-8")
            self.assertEqual(len(self.live.lint_baseline(p)), 2)



class GrowthOnly(unittest.TestCase):
    """a push or dispatched run fails only on growth; the daily run fails on a stale row too, and every run prints
    the stale row as a stale-row line (scripts/live_stale.py)"""

    def run_live(self, pinned: int, base: int, *extra: str) -> tuple[int, str]:
        import contextlib
        import io
        import unittest.mock
        import toolchain_pin_live as live
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "repo"
            (repo / ".github" / "workflows").mkdir(parents=True)
            steps = "".join(f"      - uses: dtolnay/rust-toolchain@{str(i) * 40}\n" for i in range(1, pinned + 1))
            (repo / ".github" / "workflows" / "ci.yml").write_text(
                "on: push\njobs:\n  a:\n    runs-on: ubuntu-24.04\n    steps:\n" + steps, encoding="utf-8")
            b = Path(d) / "b.toml"
            b.write_text(f'[pins]\n"ALICE-X/ci.yml" = {base}\n', encoding="utf-8")
            listed = [{"name": "ALICE-X", "full_name": "o/ALICE-X", "default_branch": "main", "size": 1}]
            out = io.StringIO()
            with unittest.mock.patch.object(live.hl, "public_repos", return_value=listed), \
                    contextlib.redirect_stdout(out):
                rc = live.main(["--baseline", str(b), "--local", f"ALICE-X={repo}", *extra])
            return rc, out.getvalue()

    def test_growth_is_red_on_a_push_run(self):
        rc, out = self.run_live(3, 2, "--growth-only")
        self.assertEqual(rc, 1, out)
        self.assertIn("found: ALICE-X/ci.yml: 3", out)

    def test_a_lower_count_is_green_on_a_push_run_and_names_the_row(self):
        rc, out = self.run_live(1, 2, "--growth-only")
        self.assertEqual(rc, 0, out)
        self.assertIn("note (stale, red on the daily run): stale: ALICE-X/ci.yml: 1 now, baseline 2", out)
        self.assertIn("stale-row: toolchain-pin conformance/toolchain-pin-baseline.toml ALICE-X/ci.yml now=1 baseline=2",
                      out)

    def test_a_lower_count_is_red_on_the_daily_run(self):
        rc, out = self.run_live(1, 2)
        self.assertEqual(rc, 1, out)
        self.assertIn("stale-row: toolchain-pin conformance/toolchain-pin-baseline.toml ALICE-X/ci.yml now=1 baseline=2",
                      out)

    def test_equal_counts_are_green_on_both_runs(self):
        self.assertEqual(self.run_live(2, 2)[0], 0)
        self.assertEqual(self.run_live(2, 2, "--growth-only")[0], 0)


if __name__ == "__main__":
    unittest.main()
