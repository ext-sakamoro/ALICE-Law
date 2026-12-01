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


class Live(unittest.TestCase):
    ROWS = '[[file]]\npath = "scripts/a.py"\nsha256 = "0"\nrepos = ["ALICE-X", "ALICE-Y", "ALICE-Z"]\n'

    def run_live(self, mains: dict[str, dict[str, str]], table: str):
        law = law_with(table, self.ROWS)
        return hk.check_live(law, read=lambda name, rel: mains.get(name, {}).get(rel))

    def test_every_main_agreeing_passes(self):
        mains = {"ALICE-X": {hk.PIN: COPIES}, "ALICE-Y": {hk.PIN: PIN, hk.MANIFEST: "x"}}
        verdict, found, n = self.run_live(mains, '[[holder]]\nname = "ALICE-X"\nwhy = "public text only"\n')
        self.assertEqual((verdict, found, n), (0, [], 2))

    def test_a_main_that_flipped_itself_is_red(self):
        mains = {"ALICE-X": {hk.PIN: PIN}, "ALICE-Y": {hk.PIN: COPIES}}
        verdict, found, _ = self.run_live(mains, "")
        self.assertEqual(verdict, 1)
        self.assertTrue(any("ALICE-Y" in f and "does not list it" in f for f in found), found)

    def test_a_listed_holder_whose_main_does_not_declare_it_is_red(self):
        mains = {"ALICE-X": {hk.PIN: PIN}}
        verdict, found, _ = self.run_live(mains, '[[holder]]\nname = "ALICE-X"\nwhy = "public text only"\n')
        self.assertEqual(verdict, 1, found)

    def test_an_unreadable_main_is_not_judged(self):
        def read(name, rel):
            raise OSError("fetch failed")
        law = law_with("", self.ROWS)
        self.assertEqual(hk.check_live(law, read=read)[0], 2)

    def test_no_pin_read_compares_nothing(self):
        self.assertEqual(self.run_live({}, "")[0], 2)


if __name__ == "__main__":
    unittest.main()
