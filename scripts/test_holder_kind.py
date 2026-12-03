#!/usr/bin/env python3
"""Tests of scripts/holder_kind.py: a pin's `g11 none` declaration against conformance/copies-only.toml"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import holder_kind as hk  # noqa: E402

PIN = "name ALICE-X\nrev " + "a" * 40 + "\ntable-sha256 " + "b" * 64 + "\nchecker-sha256 " + "c" * 64 + "\n"
COPIES = PIN + "g11 none\n"


class Declared(unittest.TestCase):
    def test_no_line_is_a_g11_holder(self):
        self.assertEqual(hk.declared_kind(PIN), hk.G11)

    def test_g11_none_is_copies_only(self):
        self.assertEqual(hk.declared_kind(COPIES), hk.COPIES_ONLY)

    def test_another_value_is_an_error(self):
        with self.assertRaises(ValueError):
            hk.declared_kind(PIN + "g11 maybe\n")

    def test_the_line_twice_is_an_error(self):
        with self.assertRaises(ValueError):
            hk.declared_kind(COPIES + "g11 none\n")

    def test_a_bare_g11_line_is_an_error(self):
        with self.assertRaises(ValueError):
            hk.declared_kind(PIN + "g11\n")


class Problems(unittest.TestCase):
    T = {"ALICE-X": "carries the public text files only"}

    def test_listed_and_declared_agree(self):
        self.assertEqual(hk.problems("ALICE-X", COPIES, False, self.T), [])

    def test_a_g11_holder_not_listed_agrees(self):
        self.assertEqual(hk.problems("ALICE-Y", PIN, True, self.T), [])

    def test_a_pin_cannot_make_itself_copies_only(self):
        # the declaration without a reviewed entry in the table is refused
        found = hk.problems("ALICE-Y", COPIES, False, self.T)
        self.assertEqual(len(found), 1)
        self.assertIn("does not list it", found[0])

    def test_a_listed_holder_whose_pin_does_not_declare_it_is_refused(self):
        found = hk.problems("ALICE-X", PIN, False, self.T)
        self.assertEqual(len(found), 1)
        self.assertIn("does not say 'g11 none'", found[0])

    def test_a_copies_only_holder_with_a_manifest_is_refused(self):
        # a G11 holder cannot hide behind the declaration, even when the table lists it
        found = hk.problems("ALICE-X", COPIES, True, self.T)
        self.assertEqual(len(found), 1)
        self.assertIn("cannot declare copies-only", found[0])

    def test_a_listed_repository_without_a_pin_is_refused(self):
        self.assertIn("has no", hk.problems("ALICE-X", None, False, self.T)[0])

    def test_a_bad_declaration_is_a_finding(self):
        self.assertIn("'g11 none'", hk.problems("ALICE-Y", PIN + "g11 yes\n", False, self.T)[0])


def law_with(entries: str, rows: str = "") -> Path:
    d = Path(tempfile.mkdtemp(prefix="holder-kind-law-"))
    (d / "conformance").mkdir()
    (d / hk.TABLE).write_text(entries, encoding="utf-8")
    (d / hk.SHARED).write_text(rows, encoding="utf-8")
    return d


class Table(unittest.TestCase):
    def test_an_entry_needs_a_why(self):
        with self.assertRaises(ValueError):
            hk.listed(law_with('[[holder]]\nname = "ALICE-X"\nwhy = " "\n'))

    def test_an_entry_twice_is_an_error(self):
        with self.assertRaises(ValueError):
            hk.listed(law_with('[[holder]]\nname = "ALICE-X"\nwhy = "a"\n[[holder]]\nname = "ALICE-X"\nwhy = "b"\n'))

    def test_a_law_without_the_table_lists_none_so_a_declaration_is_refused(self):
        d = Path(tempfile.mkdtemp(prefix="holder-kind-old-law-"))
        self.assertEqual(hk.listed(d), {})
        self.assertTrue(hk.problems("ALICE-X", COPIES, False, hk.listed(d)))

    def test_the_committed_table_reads(self):
        hk.listed()  # this checkout's table is well formed


class Repo(unittest.TestCase):
    def repo(self, files: dict[str, str]) -> Path:
        d = Path(tempfile.mkdtemp(prefix="holder-kind-repo-"))
        for rel, text in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        git = ["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "x", "--allow-empty"], check=True)
        return d

    def test_a_listed_copies_only_repository_passes(self):
        law = law_with('[[holder]]\nname = "ALICE-X"\nwhy = "public text only"\n')
        self.assertEqual(hk.check_repo(self.repo({hk.PIN: COPIES}), "ALICE-X", law), (0, []))

    def test_a_copies_only_repository_with_a_committed_manifest_is_refused(self):
        law = law_with('[[holder]]\nname = "ALICE-X"\nwhy = "public text only"\n')
        verdict, found = hk.check_repo(self.repo({hk.PIN: COPIES, hk.MANIFEST: "x = 1\n"}), "ALICE-X", law)
        self.assertEqual(verdict, 1, found)

    def test_an_uncommitted_declaration_is_not_read(self):
        # the committed pin is what lands: a working-tree edit does not change the verdict
        law = law_with("")
        repo = self.repo({hk.PIN: PIN})
        (repo / hk.PIN).write_text(COPIES, encoding="utf-8")
        self.assertEqual(hk.check_repo(repo, "ALICE-X", law), (0, []))

    def test_a_repository_without_a_pin_compares_nothing(self):
        self.assertEqual(hk.check_repo(self.repo({"README.md": "x\n"}), "ALICE-X", law_with(""))[0], 2)


PRIV = '[[holder]]\nname = "ALICE-X"\nwhy = "private, carries one shared test guard"\nprivate = true\n'
PRIV_PIN = COPIES + "visibility private\n"
RUNS = "#!/usr/bin/env bash\nset -euo pipefail\npython3 scripts/test_shared_files.py\nscripts/shared_files.sh\n"


class Private(unittest.TestCase):
    """a private copies-only holder: --live cannot read it, so it enforces its own pin and receipt"""

    def test_the_mark_reads(self):
        self.assertEqual(hk.parse_private(PRIV + X.replace("ALICE-X", "ALICE-Y")), {"ALICE-X"})
        self.assertEqual(hk.parse_table(PRIV), {"ALICE-X": "private, carries one shared test guard"})

    def test_a_mark_that_is_not_a_bool_or_an_unknown_key_is_an_error(self):
        with self.assertRaises(ValueError):
            hk.parse_private(PRIV.replace("private = true", 'private = "yes"'))
        with self.assertRaises(ValueError):
            hk.parse_private(PRIV.replace("private = true", "privat = true"))

    def test_a_private_holder_with_its_pin_and_receipt_passes(self):
        self.assertEqual(hk.private_problems("ALICE-X", PRIV_PIN, {"ALICE-X"}, True, RUNS), [])

    def test_a_private_entry_whose_pin_is_not_private_is_refused(self):
        found = hk.private_problems("ALICE-X", COPIES, {"ALICE-X"}, True, RUNS)
        self.assertEqual(len(found), 1, found)
        self.assertIn("does not say 'visibility private'", found[0])

    def test_a_private_pin_whose_entry_is_not_marked_is_refused(self):
        found = hk.private_problems("ALICE-X", PRIV_PIN, set(), True, RUNS)
        self.assertEqual(len(found), 1, found)
        self.assertIn("does not mark it private", found[0])

    def test_a_private_holder_without_the_shared_check_is_refused(self):
        found = hk.private_problems("ALICE-X", PRIV_PIN, {"ALICE-X"}, False, RUNS)
        self.assertEqual(len(found), 1, found)
        self.assertIn("carries scripts/shared_files.sh", found[0])

    def test_a_private_holder_whose_receipt_does_not_run_the_check_is_refused(self):
        for preflight in (None, "#!/usr/bin/env bash\npython3 scripts/test_shared_files.py\n",
                          "# scripts/shared_files.sh runs in CI only\n"):
            found = hk.private_problems("ALICE-X", PRIV_PIN, {"ALICE-X"}, True, preflight)
            self.assertEqual(len(found), 1, (preflight, found))
            self.assertIn("compares none of its copies", found[0])

    def test_a_g11_holder_is_not_this_rule_s(self):
        self.assertEqual(hk.private_problems("ALICE-X", PIN + "visibility private\n", set(), False, None), [])

    def test_live_reads_no_private_holder_and_counts_none_of_them(self):
        law = law_with(PRIV + X.replace("ALICE-X", "ALICE-Y"), GitLaw.ROWS)
        self.assertNotIn("ALICE-X", hk.holders(law))
        self.assertIn("ALICE-Y", hk.holders(law))

    def test_check_repo_applies_the_private_rule(self):
        law = law_with(PRIV)
        ok = Repo.repo(None, {hk.PIN: PRIV_PIN, hk.SHARED_CHECK: "#!/bin/sh\n", hk.PREFLIGHT: RUNS})
        self.assertEqual(hk.check_repo(ok, "ALICE-X", law), (0, []))
        bad = Repo.repo(None, {hk.PIN: PRIV_PIN, hk.SHARED_CHECK: "#!/bin/sh\n", hk.PREFLIGHT: "true\n"})
        self.assertEqual(hk.check_repo(bad, "ALICE-X", law)[0], 1)


DAY = 86400
T0 = 1_700_000_000
X = '[[holder]]\nname = "ALICE-X"\nwhy = "public text only"\n'


class GitLaw:
    """an ALICE-Law history: commit(table) appends one commit of the copies-only table at T0 + day days"""
    ROWS = '[[file]]\npath = "scripts/a.py"\nsha256 = "0"\nrepos = ["ALICE-X", "ALICE-Y", "ALICE-Z"]\n'

    def __init__(self):
        self.d = Path(tempfile.mkdtemp(prefix="holder-kind-git-law-"))
        (self.d / "conformance").mkdir()
        (self.d / hk.SHARED).write_text(self.ROWS, encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.d)], check=True)

    def commit(self, table: str, day: float = 0) -> str:
        (self.d / hk.TABLE).write_text(table, encoding="utf-8")
        when = f"@{int(T0 + day * DAY)} +0000"
        env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        g = ["git", "-C", str(self.d), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(g + ["add", "-A"], check=True, env=env)
        subprocess.run(g + ["commit", "-qm", f"day {day}", "--allow-empty"], check=True, env=env)
        return subprocess.run(["git", "-C", str(self.d), "rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True, encoding="utf-8").stdout.strip()

    def side(self, table: str) -> str:
        """a commit off HEAD's line (a branch commit), HEAD unchanged"""
        head = subprocess.run(["git", "-C", str(self.d), "rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True, encoding="utf-8").stdout.strip()
        sha = self.commit(table)
        subprocess.run(["git", "-C", str(self.d), "reset", "-q", "--hard", head], check=True)
        return sha


def pin(rev: str, copies: bool) -> str:
    return "name ALICE-X\nrev " + rev + "\ntable-sha256 " + "b" * 64 + "\nchecker-sha256 " + "c" * 64 + "\n" + (
        "g11 none\n" if copies else "")


class Live(unittest.TestCase):
    def run_live(self, law: GitLaw, mains: dict[str, dict[str, str]], now_day: float = 1):
        return hk.check_live(law.d, read=lambda name, rel: mains.get(name, {}).get(rel), now=T0 + now_day * DAY)

    def test_law_lands_first_then_the_pin_both_green(self):
        law = GitLaw()
        old = law.commit("")
        x = law.commit(X, day=1)
        # the entry is on main, the holder's pin still names the old rev: pending, green
        verdict, found, n, pending = self.run_live(law, {"ALICE-X": {hk.PIN: pin(old, False)}}, now_day=2)
        self.assertEqual((verdict, found, n), (0, [], 1))
        self.assertEqual(len(pending), 1)
        self.assertIn("pending pin, listed 1.0 d ago", pending[0])
        # no pin at all yet is pending too
        self.assertEqual(self.run_live(law, {"ALICE-X": {}}, now_day=2)[0], 0)
        # the pin lands at the rev that lists it: green, nothing pending
        self.assertEqual(self.run_live(law, {"ALICE-X": {hk.PIN: pin(x, True)}}, now_day=2), (0, [], 1, []))

    def test_a_pending_pin_turns_red_after_the_limit(self):
        law = GitLaw()
        old = law.commit("")
        law.commit(X, day=1)
        mains = {"ALICE-X": {hk.PIN: pin(old, False)}}
        # the limit is 7 days (a fixed number, not read from the module): 6.9 d green, 7.1 d and 7.9 d red
        self.assertEqual(self.run_live(law, mains, now_day=1 + 6.9)[0], 0)
        for age in (7.1, 7.9):
            verdict, found, _, pending = self.run_live(law, mains, now_day=1 + age)
            self.assertEqual((verdict, pending), (1, []), age)
            self.assertIn("over 7 d", found[0])

    def test_the_age_counts_from_the_oldest_commit_of_the_unbroken_listing(self):
        law = GitLaw()
        old = law.commit("")
        law.commit(X, day=1)
        law.commit(X + '[[holder]]\nname = "ALICE-Z"\nwhy = "z"\n', day=5)  # another entry: X's age is unchanged
        self.assertIn("listed 5.0 d ago", self.run_live(law, {"ALICE-X": {hk.PIN: pin(old, False)}}, now_day=6)[3][0])
        law.commit("", day=6)
        law.commit(X, day=7)  # removed and listed again: the age restarts
        self.assertIn("listed 1.0 d ago", self.run_live(law, {"ALICE-X": {hk.PIN: pin(old, False)}}, now_day=8)[3][0])

    def test_a_pin_at_a_branch_commit_is_red(self):
        # the holder lands first, naming an ALICE-Law commit not on main that lists it
        law = GitLaw()
        law.commit("")
        branch = law.side(X)
        verdict, found, _, _ = self.run_live(law, {"ALICE-X": {hk.PIN: pin(branch, True)}})
        self.assertEqual(verdict, 1)
        self.assertIn("not on this ALICE-Law's main", found[0])

    def test_a_pin_at_an_unknown_rev_is_red(self):
        law = GitLaw()
        law.commit(X)
        self.assertEqual(self.run_live(law, {"ALICE-X": {hk.PIN: pin("e" * 40, True)}})[0], 1)

    def test_main_removes_the_entry_and_the_stale_pin_is_red(self):
        law = GitLaw()
        x = law.commit(X)
        law.commit("", day=1)
        verdict, found, _, _ = self.run_live(law, {"ALICE-X": {hk.PIN: pin(x, True)}}, now_day=2)
        self.assertEqual(verdict, 1)
        self.assertTrue(any("no longer does" in f for f in found), found)

    def test_a_pin_that_flipped_itself_is_red(self):
        law = GitLaw()
        y = law.commit("")
        verdict, found, _, _ = self.run_live(law, {"ALICE-Y": {hk.PIN: pin(y, True)}})
        self.assertEqual(verdict, 1)
        self.assertTrue(any("ALICE-Y" in f and "does not list it" in f for f in found), found)

    def test_a_pin_at_a_listing_rev_without_the_declaration_is_red(self):
        law = GitLaw()
        x = law.commit(X)
        verdict, found, _, _ = self.run_live(law, {"ALICE-X": {hk.PIN: pin(x, False)}})
        self.assertEqual(verdict, 1)
        self.assertIn("does not say 'g11 none'", found[0])

    def test_a_copies_only_holder_with_a_manifest_is_red(self):
        law = GitLaw()
        x = law.commit(X)
        self.assertEqual(self.run_live(law, {"ALICE-X": {hk.PIN: pin(x, True), hk.MANIFEST: "x"}})[0], 1)

    def test_g11_holders_and_agreeing_copies_only_pass(self):
        law = GitLaw()
        x = law.commit(X)
        mains = {"ALICE-X": {hk.PIN: pin(x, True)}, "ALICE-Y": {hk.PIN: pin(x, False), hk.MANIFEST: "x"},
                 "ALICE-Z": {hk.PIN: pin("e" * 40, False), hk.MANIFEST: "x"}}  # a G11 pin's rev is not this check's
        self.assertEqual(self.run_live(law, mains), (0, [], 3, []))

    def test_an_unreadable_main_is_not_judged(self):
        def read(name, rel):
            raise OSError("fetch failed")
        law = GitLaw()
        law.commit("")
        self.assertEqual(hk.check_live(law.d, read=read, now=T0)[0], 2)

    def test_no_pin_read_compares_nothing(self):
        law = GitLaw()
        law.commit("")
        self.assertEqual(self.run_live(law, {})[0], 2)


if __name__ == "__main__":
    unittest.main()
