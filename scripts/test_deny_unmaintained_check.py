#!/usr/bin/env python3
"""Tests of scripts/deny_unmaintained_check.py and the baseline of scripts/deny_unmaintained_live.py."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deny_unmaintained_check as t  # noqa: E402

BOTH = '[advisories]\nversion = 2\nunmaintained = "all"\nunused-ignored-advisory = "deny"\nignore = ["RUSTSEC-2024-0436"]\n'


def suffixes(text: str) -> list[str]:
    return [s for s, _ in t.findings("deny.toml", text)]


class Findings(unittest.TestCase):
    def test_both_keys_set_is_clean(self):
        self.assertEqual(t.findings("deny.toml", BOTH), [])

    def test_unmaintained_absent_is_a_finding(self):
        text = BOTH.replace('unmaintained = "all"\n', "")
        self.assertEqual(suffixes(text), ["unmaintained"])
        self.assertIn("unmaintained is absent", t.findings("deny.toml", text)[0][1])

    def test_unmaintained_workspace_is_a_finding(self):
        text = BOTH.replace('unmaintained = "all"', 'unmaintained = "workspace"')
        self.assertEqual(suffixes(text), ["unmaintained"])
        self.assertIn("'workspace'", t.findings("deny.toml", text)[0][1])

    def test_unused_ignored_warn_is_a_finding(self):
        text = BOTH.replace('unused-ignored-advisory = "deny"', 'unused-ignored-advisory = "warn"')
        self.assertEqual(suffixes(text), ["unused-ignored"])

    def test_a_file_without_advisories_has_both_findings(self):
        self.assertEqual(suffixes('[licenses]\nallow = ["MIT"]\n'), ["unmaintained", "unused-ignored"])

    def test_the_keys_outside_advisories_do_not_count(self):
        text = 'unmaintained = "all"\nunused-ignored-advisory = "deny"\n[advisories]\nversion = 2\n'
        self.assertEqual(suffixes(text), ["unmaintained", "unused-ignored"])

    def test_a_file_that_does_not_parse_is_a_finding(self):
        self.assertEqual(suffixes("[advisories\n"), ["parse"])

    def test_deny_toml_paths(self):
        self.assertTrue(t.is_deny_toml("deny.toml"))
        self.assertTrue(t.is_deny_toml("fuzz/deny.toml"))
        self.assertFalse(t.is_deny_toml("not-deny.toml"))
        self.assertFalse(t.is_deny_toml("deny.toml.bak"))


class Repo(unittest.TestCase):
    def run_cli(self, files: dict[str, str]) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            for name, text in files.items():
                p = Path(d) / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
            (Path(d) / "README.md").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "-C", d, "add", "-A"], check=True)
            return subprocess.run([sys.executable, str(Path(t.__file__)), "--repo", d],
                                  capture_output=True, text=True, encoding="utf-8")

    def test_no_deny_toml_read_is_exit_2(self):
        r = self.run_cli({})
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("0 deny.toml read", r.stdout)

    def test_a_finding_is_exit_1_and_names_the_row(self):
        r = self.run_cli({"deny.toml": BOTH, "fuzz/deny.toml": "[advisories]\nversion = 2\n"})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("found: fuzz/deny.toml#unmaintained:", r.stdout)
        self.assertIn("found: fuzz/deny.toml#unused-ignored:", r.stdout)
        self.assertIn("2 deny.toml read, 2 finding(s)", r.stdout)

    def test_clean_files_are_exit_0(self):
        r = self.run_cli({"deny.toml": BOTH})
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_an_untracked_deny_toml_is_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q", d], check=True)
            (Path(d) / "deny.toml").write_text("[advisories]\n", encoding="utf-8")
            found, n = t.check_repo(Path(d))
            self.assertEqual((found, n), ([], 0))


class Baseline(unittest.TestCase):
    """the live run's ratchet: rows <repository>/<path>#<key> may only go away; a resolved row is a prune line for
    7 days after its deny.toml changed and red after that"""

    def setUp(self):
        import deny_unmaintained_live as live
        self.live = live

    NOW = 1_800_000_000.0
    DAY = 86400.0

    def test_equal_rows_pass(self):
        rows = {"A/deny.toml#unmaintained"}
        self.assertEqual(self.live.compare(rows, set(rows), {}, self.NOW), ([], []))

    def test_a_new_finding_is_red(self):
        red, prune = self.live.compare({"A/deny.toml#unmaintained", "B/fuzz/deny.toml#unused-ignored"},
                                       {"A/deny.toml#unmaintained"}, {}, self.NOW)
        self.assertEqual(([x.split(":")[0] for x in red], prune), (["found"], []))

    def test_a_resolved_row_is_a_prune_line_through_day_7(self):
        for days in (0.0, 3.0, 7.0):
            red, prune = self.live.compare(set(), {"A/fuzz/deny.toml#unmaintained"},
                                           {"A/fuzz/deny.toml": self.NOW - days * self.DAY}, self.NOW)
            self.assertEqual((red, [x.split(":")[0] for x in prune]), ([], ["prune"]), days)

    def test_a_resolved_row_is_red_from_day_8(self):
        red, prune = self.live.compare(set(), {"A/deny.toml#unused-ignored"},
                                       {"A/deny.toml": self.NOW - 8 * self.DAY}, self.NOW)
        self.assertEqual(([x.split(":")[0] for x in red], prune), (["stale"], []))

    def test_a_resolved_row_of_unknown_age_is_red(self):
        red, prune = self.live.compare(set(), {"A/deny.toml#unmaintained"}, {"A/deny.toml": None}, self.NOW)
        self.assertEqual(([x.split(":")[0] for x in red], prune), (["stale"], []))
        red, _ = self.live.compare(set(), {"A/deny.toml#unmaintained"}, {}, self.NOW)
        self.assertEqual([x.split(":")[0] for x in red], ["stale"])

    def test_split_a_stale_row_from_growth_and_name_it(self):
        # (scripts/live_stale.py: a stale row past its grace is red on the daily run, a note on a push or dispatched
        # run, and named in a stale-row line; growth stays red on both; a row in its grace is a prune line only)
        growth, stale, prune, rows = self.live.compare_split(
            {"B/deny.toml#unmaintained"}, {"A/deny.toml#unused-ignored", "C/deny.toml#unmaintained"},
            {"A/deny.toml": self.NOW - 8 * self.DAY, "C/deny.toml": self.NOW - self.DAY}, self.NOW)
        self.assertEqual([x.split(":")[0] for x in growth], ["found"])
        self.assertEqual([x.split(":")[0] for x in stale], ["stale"])
        self.assertEqual([x.split(":")[0] for x in prune], ["prune"])
        self.assertEqual(rows, ["stale-row: deny-unmaintained conformance/deny-unmaintained-baseline.toml "
                                "A/deny.toml#unused-ignored now=0 baseline=1"])

    def test_a_new_finding_stays_red_beside_prune_lines(self):
        red, prune = self.live.compare({"B/deny.toml#unmaintained"}, {"A/deny.toml#unmaintained"},
                                       {"A/deny.toml": self.NOW - self.DAY}, self.NOW)
        self.assertEqual(([x.split(":")[0] for x in red], [x.split(":")[0] for x in prune]), (["found"], ["prune"]))

    def test_last_change_is_unknown_on_a_shallow_boundary(self):
        # a depth-1 clone holds every file in its one (boundary) commit: that says nothing about when deny.toml changed
        with tempfile.TemporaryDirectory() as d:
            src, g = Path(d) / "src", Path(d) / "g"
            env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                   "GIT_COMMITTER_EMAIL": "t@t", "PATH": __import__("os").environ["PATH"]}
            run = lambda *a, **k: subprocess.run(a, check=True, capture_output=True, env=env, **k)
            run("git", "init", "-q", "-b", "main", str(src))
            (src / "deny.toml").write_text("[advisories]\n", encoding="utf-8")
            run("git", "-C", str(src), "add", "-A")
            run("git", "-C", str(src), "commit", "-q", "-m", "a")
            (src / "other.txt").write_text("x\n", encoding="utf-8")
            run("git", "-C", str(src), "add", "-A")
            run("git", "-C", str(src), "commit", "-q", "-m", "b")
            run("git", "init", "-q", str(g))
            run("git", "-C", str(g), "fetch", "-q", "--depth", "1", f"file://{src}", "+refs/heads/main:refs/remotes/origin/main")
            self.assertIsNone(self.live.last_change(g, "deny.toml"))
            run("git", "-C", str(g), "fetch", "-q", "--unshallow", f"file://{src}", "+refs/heads/main:refs/remotes/origin/main")
            self.assertIsNotNone(self.live.last_change(g, "deny.toml"))

    def test_write_then_load_round_trips(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            rows = {"A/deny.toml#unmaintained", "B/fuzz/deny.toml#unused-ignored"}
            self.live.write_baseline(p, rows)
            self.assertEqual(self.live.load_baseline(p), rows)
            self.assertEqual(self.live.lint_baseline(p), [])

    def test_the_committed_baseline_is_well_formed(self):
        rows = self.live.load_baseline(self.live.BASELINE)
        self.assertTrue(rows)
        self.assertEqual(self.live.lint_baseline(self.live.BASELINE), [])

    def test_a_malformed_row_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            p.write_text('[files]\n"A/deny.toml#unmaintained" = 2\n"A/deny.toml" = 1\n"A/x.toml#unmaintained" = 1\n',
                         encoding="utf-8")
            self.assertEqual(len(self.live.lint_baseline(p)), 3)

    def test_an_empty_baseline_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            p.write_text("[files]\n", encoding="utf-8")
            self.assertEqual(len(self.live.lint_baseline(p)), 1)



class Quota(unittest.TestCase):
    """the live run reads the account's REST quota before any other API call and refuses below the reserve"""

    def setUp(self):
        import deny_unmaintained_live as live
        self.live = live
        self.saved = (live.read_quota, live.reserve_here, live.hl.public_repos)
        self.listed = []
        live.hl.public_repos = lambda owner: self.listed.append(owner) or []

    def tearDown(self):
        self.live.read_quota, self.live.reserve_here, self.live.hl.public_repos = self.saved

    def run_main(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.live.main([])
        return rc, out.getvalue()

    def test_a_low_quota_exits_1_before_any_listing(self):
        self.live.read_quota = lambda: (264, 1_800_000_000)
        self.live.reserve_here = lambda: 1500
        rc, out = self.run_main()
        self.assertEqual((rc, self.listed), (1, []))
        self.assertIn("not started", out)

    def test_an_unreadable_quota_exits_1_before_any_listing(self):
        self.live.read_quota = lambda: None
        self.live.reserve_here = lambda: 0
        rc, out = self.run_main()
        self.assertEqual((rc, self.listed), (1, []))
        self.assertIn("could not be read", out)

    def test_enough_quota_goes_on_to_the_listing(self):
        self.live.read_quota = lambda: (4000, 1_800_000_000)
        self.live.reserve_here = lambda: 1500
        rc, out = self.run_main()
        self.assertEqual((rc, self.listed), (2, ["ext-sakamoro"]))
        self.assertIn("no public repository listed", out)

    def test_the_reserve_is_0_only_in_github_actions(self):
        self.assertEqual(self.saved[1]({"GITHUB_ACTIONS": "true"}), 0)
        self.assertEqual(self.saved[1]({}), self.live.RESERVE)

    def test_the_refusal_rule(self):
        self.assertIsNone(self.live.quota_refusal(10, (1510, 0), 1500))
        self.assertIsNotNone(self.live.quota_refusal(10, (1509, 0), 1500))
        self.assertIsNotNone(self.live.quota_refusal(0, None, 0))

if __name__ == "__main__":
    unittest.main()
