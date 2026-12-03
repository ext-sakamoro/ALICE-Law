#!/usr/bin/env python3
"""Tests of scripts/tests_ran_evidence.py: the exit code, the evidence file and the --list cross-check.

A fake test command (a shell script printing what cargo and a test binary print, one pipe) and a fake test binary
(answering `--list --format terse`) stand in for cargo, so the tests need no build.

    python3 scripts/test_tests_ran_evidence.py
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tre", HERE / "tests_ran_evidence.py")
tre = importlib.util.module_from_spec(spec)
sys.modules["tre"] = tre
spec.loader.exec_module(tre)


def script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class Evidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bin = self.root / "target" / "debug" / "deps"
        self.bin.mkdir(parents=True)
        self.cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def binary(self, name: str, tests: int) -> None:
        lines = "".join(f"echo 't{i}: test'\n" for i in range(tests))
        script(self.bin / name, f'[ "$1" = --list ] && {{ {lines} exit 0; }}\nexit 0\n')

    def command(self, out: str, code: int = 0) -> list[str]:
        (self.root / "out.txt").write_text(out, encoding="utf-8")
        return [str(script(self.root / "cmd.sh", f"cat '{self.root}/out.txt' >&2\nexit {code}\n"))]

    def run_main(self, out: str, code: int = 0, step: str = "s") -> tuple[int, dict]:
        cmd = self.command(out, code)
        sink = io.StringIO()
        orig = sys.stdout
        try:
            sys.stdout = sink
            rc = tre.main(["--step", step, "--", *cmd])
        finally:
            sys.stdout = orig
        return rc, json.loads((self.root / "tests-ran" / f"{step}.json").read_text(encoding="utf-8"))

    def test_a_clean_run_is_written_and_cross_checked(self):
        self.binary("a-1", 3)
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 3 tests\n"
                               "test result: ok. 2 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 0)
        self.assertEqual(ev["crosscheck"], [])
        t = ev["targets"][0]
        self.assertEqual((t["path"], t["count"], t["executed"], t["ignored"], t["filtered"], t["listed"], t["ok"]),
                         ("tests/a.rs", 3, 2, 1, 0, 3, True))

    def test_the_command_exit_code_is_passed_through_unchanged(self):
        self.binary("a-1", 1)
        for code in (101, 3, 1):
            with self.subTest(code=code):
                rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                                       "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 filtered out\n", code)
                self.assertEqual(rc, code)
                self.assertEqual(ev["exit"], code)

    def test_a_binary_that_ran_fewer_tests_than_it_lists_fails_the_step(self):
        self.binary("a-1", 5)  # 5 tests held, the run accounts for 3
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 3 tests\n"
                               "test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertEqual(len(ev["crosscheck"]), 1)
        self.assertIn("!= 5 listed", ev["crosscheck"][0])

    def test_filtered_out_tests_count_towards_the_listed_total(self):
        self.binary("a-1", 5)
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 4 filtered out\n")
        self.assertEqual((rc, ev["crosscheck"]), (0, []))

    def test_a_child_libtest_does_not_count_as_the_binary_result(self):
        self.binary("a-1", 8)
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 8 tests\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 7 filtered out\n"
                               "test result: ok. 7 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual((rc, ev["crosscheck"]), (0, []))
        self.assertEqual(ev["targets"][0]["ignored"], 1)

    def test_a_wasm_binary_is_not_listed(self):
        wasm = self.root / "target" / "wasm32-wasip1" / "debug" / "deps"
        wasm.mkdir(parents=True)
        (wasm / "w-1.wasm").write_bytes(b"\0asm")  # present, but not a native binary to list
        out = ("     Running tests/w.rs (target/wasm32-wasip1/debug/deps/w-1.wasm)\n"
               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        rc, ev = self.run_main(out)
        self.assertEqual((rc, ev["crosscheck"]), (0, []))
        self.assertIsNone(ev["targets"][0]["listed"])

    def test_a_native_binary_that_is_not_a_file_fails_the_step(self):
        # a command run against another directory (--manifest-path, -C, another target dir): the binary cargo names
        # is not under the wrapper's cwd, so nothing can be listed; the step fails rather than pass having compared 0
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertEqual(len(ev["crosscheck"]), 1)
        self.assertIn("binary not found: target/debug/deps/a-1", ev["crosscheck"][0])
        self.assertIsNone(ev["targets"][0]["listed"])

    def test_one_missing_binary_among_listed_ones_still_fails_the_step(self):
        self.binary("a-1", 1)
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
                               "     Running tests/b.rs (target/debug/deps/b-2)\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertEqual([c.split(":")[0] for c in ev["crosscheck"]], ["tests/b.rs"])

    def test_a_missing_binary_does_not_replace_a_failing_exit_code(self):
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                               "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 filtered out\n", 101)
        self.assertEqual(rc, 101)
        self.assertIn("binary not found", ev["crosscheck"][0])

    def test_a_running_line_that_names_no_binary_fails_the_step(self):
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertIn("names no binary", ev["crosscheck"][0])

    def test_a_binary_that_cannot_list_fails_the_step(self):
        script(self.bin / "a-1", "exit 2\n")
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertIn("--list --format terse failed", ev["crosscheck"][0])

    def test_an_unwritable_evidence_dir_is_exit_2(self):
        self.binary("a-1", 1)
        (self.root / "blocker").write_text("", encoding="utf-8")
        cmd = self.command("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
                           "test result: ok. 1 passed; 0 failed; 0 ignored; 0 filtered out\n")
        sink = io.StringIO()
        orig = sys.stdout
        try:
            sys.stdout = sink
            rc = tre.main(["--step", "s", "--out", str(self.root / "blocker" / "x"), "--", *cmd])
        finally:
            sys.stdout = orig
        self.assertEqual(rc, 2)

    def test_the_commit_and_run_come_from_the_ci_environment(self):
        self.binary("a-1", 1)
        out = ("     Running tests/a.rs (target/debug/deps/a-1)\nrunning 1 test\n"
               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        sha = "0123456789abcdef0123456789abcdef01234567"
        old = {k: os.environ.get(k) for k in ("GITHUB_SHA", "GITHUB_RUN_ID")}
        try:
            os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"] = sha, "4711"
            _, ev = self.run_main(out)
            self.assertEqual((ev["commit"], ev["run"]), (sha, "4711"))
            del os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"]
            _, ev = self.run_main(out)  # outside CI and outside a git tree: no commit to claim
            self.assertEqual((ev["commit"], ev["run"]), (None, None))
            subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                            "-m", "x"], cwd=self.root, check=True)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, capture_output=True, text=True,
                                  check=True).stdout.strip()
            _, ev = self.run_main(out)  # a local run: git's HEAD where it runs
            self.assertEqual((ev["commit"], ev["run"]), (head, None))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_no_command_is_a_usage_error(self):
        self.assertEqual(tre.main(["--step", "s"]), 2)
        self.assertEqual(tre.main(["--step", "s", "--"]), 2)


if __name__ == "__main__":
    unittest.main()
