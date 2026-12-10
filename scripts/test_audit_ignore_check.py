#!/usr/bin/env python3
"""Tests of scripts/audit_ignore_check.py and the baseline compare of scripts/audit_ignore_live.py."""
import contextlib
import io
import sys
import tempfile
import unittest
import unittest.mock
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_ignore_check as a  # noqa: E402
import audit_ignore_live as live  # noqa: E402


def quiet_main(argv: list[str]) -> int:
    """run the check's main with its printed findings captured (a fixture's findings must not read as real ones)"""
    with contextlib.redirect_stdout(io.StringIO()):
        return a.main(argv)


def wf(run: str) -> str:
    return "name: Security\non: push\njobs:\n  audit:\n    runs-on: ubuntu-24.04\n    steps:\n" + run


CONTINUED = wf("      - name: Run cargo audit\n        run: |\n          cargo audit --deny yanked \\\n"
               "            --ignore RUSTSEC-2024-0436 \\\n            --ignore RUSTSEC-2026-0192\n")


class Flags(unittest.TestCase):
    def test_flags_on_continued_lines_are_one_command(self):
        found = a.findings("security-audit.yml", CONTINUED)
        self.assertEqual(len(found), 2)
        self.assertIn("RUSTSEC-2024-0436", found[0])
        self.assertIn("security-audit.yml:9:", found[0])

    def test_equals_form_and_same_line(self):
        text = wf("      - run: cargo audit --ignore=RUSTSEC-2025-0141 --deny warnings --ignore RUSTSEC-2025-0020\n")
        self.assertEqual([adv for _, adv in a.flags(text)], ["RUSTSEC-2025-0141", "RUSTSEC-2025-0020"])

    def test_cargo_hyphen_audit_binary_counts(self):
        self.assertEqual(len(a.flags("run: cargo-audit audit --ignore RUSTSEC-2025-0001\n")), 1)

    def test_plain_audit_and_audit_toml_are_not_findings(self):
        self.assertEqual(a.findings("security-audit.yml", wf("      - run: cargo audit --deny yanked\n")), [])

    def test_ignore_of_another_tool_is_not_a_finding(self):
        # `--ignore` of a command that is not cargo audit, and a flag before `cargo audit` on the same line
        text = wf("      - run: cargo deny check --ignore x\n      - run: grep --ignore-case y && cargo audit\n")
        self.assertEqual(a.flags(text), [])

    def test_a_commented_flag_is_not_read(self):
        text = wf("      - run: cargo audit --deny yanked  # --ignore RUSTSEC-2024-0436\n"
                  "      # cargo audit --ignore RUSTSEC-2026-0192\n")
        self.assertEqual(a.flags(text), [])

    def test_preflight_is_read_and_zero_files_is_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            r = Path(d)
            self.assertEqual(quiet_main(["--repo", d]), 2)
            (r / "scripts").mkdir()
            (r / "scripts" / "preflight.sh").write_text("( cargo audit --deny yanked \\\n  --ignore RUSTSEC-2024-0436 )\n")
            found, n = a.check_repo(r)
            self.assertEqual((n, len(found)), (1, 1))
            self.assertTrue(found[0].startswith("preflight.sh:1:"))
            self.assertEqual(quiet_main(["--repo", d]), 1)
            (r / "scripts" / "preflight.sh").write_text("( cargo audit --deny yanked )\n")
            self.assertEqual(quiet_main(["--repo", d]), 0)


class Baseline(unittest.TestCase):
    def test_compare_is_a_ratchet(self):
        base = {"ALICE-X/security-audit.yml": 2, "ALICE-X/preflight.sh": 2}
        self.assertEqual(live.compare(Counter(base), base), [])
        more = live.compare(Counter({**base, "ALICE-Y/ci.yml": 1}), base)
        self.assertTrue(more and more[0].startswith("found: ALICE-Y/ci.yml: 1"))
        fewer = live.compare(Counter({"ALICE-X/security-audit.yml": 2}), base)
        self.assertTrue(fewer and fewer[0].startswith("stale: ALICE-X/preflight.sh: 0 now, baseline 2"))

    def test_lint_accepts_an_empty_table_and_rejects_bad_rows(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            p.write_text("[flags]\n")
            self.assertEqual(live.lint_baseline(p), [])
            p.write_text('[flags]\n"ALICE-X/preflight.sh" = 2\n"ALICE-X/README.md" = 1\n"ALICE-X/ci.yml" = 0\n')
            problems = live.lint_baseline(p)
            self.assertEqual(len(problems), 2)

    def test_write_then_load_round_trips(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            live.write_baseline(p, Counter({"ALICE-X/preflight.sh": 3, "ALICE-X/ci.yml": 0}))
            self.assertEqual(live.load_baseline(p), {"ALICE-X/preflight.sh": 3})

    def test_the_committed_baseline_is_well_formed(self):
        self.assertEqual(live.lint_baseline(live.BASELINE), [])

    def test_this_repository_reads_files(self):
        found, n = a.check_repo(Path(__file__).resolve().parent.parent)
        self.assertGreater(n, 0)
        self.assertEqual(found, [], found)



class GrowthOnly(unittest.TestCase):
    """a push or dispatched run fails only on growth; the daily run fails on a stale row too, and every run prints
    the stale row as a stale-row line (scripts/live_stale.py)"""

    def run_live(self, flags: int, base: int, *extra: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "repo"
            (repo / "scripts").mkdir(parents=True)
            body = "".join(f"cargo audit --ignore RUSTSEC-2026-{i:04d}\n" for i in range(flags)) or "cargo audit\n"
            (repo / "scripts" / "preflight.sh").write_text("#!/bin/sh\n" + body, encoding="utf-8")
            b = Path(d) / "b.toml"
            b.write_text(f'[flags]\n"ALICE-X/preflight.sh" = {base}\n', encoding="utf-8")
            listed = [{"name": "ALICE-X", "full_name": "o/ALICE-X", "default_branch": "main", "size": 1}]
            out = io.StringIO()
            with unittest.mock.patch.object(live.hl, "public_repos", return_value=listed), \
                    contextlib.redirect_stdout(out):
                rc = live.main(["--baseline", str(b), "--local", f"ALICE-X={repo}", *extra])
            return rc, out.getvalue()

    def test_growth_is_red_on_a_push_run(self):
        rc, out = self.run_live(3, 2, "--growth-only")
        self.assertEqual(rc, 1, out)
        self.assertIn("found: ALICE-X/preflight.sh: 3", out)

    def test_a_lower_count_is_green_on_a_push_run_and_names_the_row(self):
        rc, out = self.run_live(1, 2, "--growth-only")
        self.assertEqual(rc, 0, out)
        self.assertIn("note (stale, red on the daily run): stale: ALICE-X/preflight.sh: 1 now, baseline 2", out)
        self.assertIn("stale-row: audit-ignore conformance/audit-ignore-flags-baseline.toml ALICE-X/preflight.sh "
                      "now=1 baseline=2", out)

    def test_a_lower_count_is_red_on_the_daily_run(self):
        rc, out = self.run_live(0, 2)
        self.assertEqual(rc, 1, out)
        self.assertIn("stale: ALICE-X/preflight.sh: 0 now, baseline 2", out)
        self.assertIn("stale-row: audit-ignore conformance/audit-ignore-flags-baseline.toml ALICE-X/preflight.sh "
                      "now=0 baseline=2", out)

    def test_equal_counts_are_green_on_both_runs(self):
        self.assertEqual(self.run_live(2, 2)[0], 0)
        self.assertEqual(self.run_live(2, 2, "--growth-only")[0], 0)


if __name__ == "__main__":
    unittest.main()
