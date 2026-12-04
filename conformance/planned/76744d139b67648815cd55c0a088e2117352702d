#!/usr/bin/env python3
"""Tests of scripts/tests_ran_evidence.py: the exit code, the evidence file and the --list cross-check.

A fake test command (a Python script printing what cargo and a test binary print, one pipe) and a fake test binary
(a Python program answering `--list --format terse`) stand in for cargo, so the tests need no build. Both run through
this interpreter, never a shell: the binary is launched by its path as the wrapper launches cargo's, so on Windows it
is a `.cmd` beside the program (EXE) and the `Running` lines name it with that suffix.

    python3 scripts/test_tests_ran_evidence.py
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tre", HERE / "tests_ran_evidence.py")
tre = importlib.util.module_from_spec(spec)
sys.modules["tre"] = tre
spec.loader.exec_module(tre)


EXE = ".cmd" if os.name == "nt" else ""  # what a fake binary's path ends with (cargo's would end with .exe)
DEPS = "target/debug/deps/"


def program(path: Path, body: str) -> Path:
    """a fake binary launched by its path (path + EXE): runs the Python `body` (sys imported) through this interpreter"""
    if os.name == "nt":
        src = path.with_name(path.name + "_fake.py")
        src.write_text("import sys\n" + body, encoding="utf-8")
        exe = path.with_name(path.name + EXE)
        exe.write_text(f'@"{sys.executable}" "{src}" %*\r\n', encoding="utf-8")
        return exe
    path.write_text(f"#!{sys.executable}\nimport sys\n" + body, encoding="utf-8")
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
        program(self.bin / name, f"if sys.argv[1:2] == ['--list']:\n    for i in range({tests}):\n"
                                 f"        print(f't{{i}}: test')\nsys.exit(0)\n")

    def command(self, out: str, code: int = 0) -> list[str]:
        (self.root / "out.txt").write_text(out, encoding="utf-8")
        cmd = self.root / "cmd.py"
        cmd.write_text(f"import sys\nwith open({str(self.root / 'out.txt')!r}, encoding='utf-8') as f:\n"
                       f"    sys.stderr.write(f.read())\nsys.exit({code})\n", encoding="utf-8")
        return [sys.executable, str(cmd)]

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
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 3 tests\n"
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
                rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                                       "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 filtered out\n", code)
                self.assertEqual(rc, code)
                self.assertEqual(ev["exit"], code)

    def test_a_binary_that_ran_fewer_tests_than_it_lists_fails_the_step(self):
        self.binary("a-1", 5)  # 5 tests held, the run accounts for 3
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 3 tests\n"
                               "test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertEqual(len(ev["crosscheck"]), 1)
        self.assertIn("!= 5 listed", ev["crosscheck"][0])

    def test_filtered_out_tests_count_towards_the_listed_total(self):
        self.binary("a-1", 5)
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 4 filtered out\n")
        self.assertEqual((rc, ev["crosscheck"]), (0, []))

    def test_a_child_libtest_does_not_count_as_the_binary_result(self):
        self.binary("a-1", 8)
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 8 tests\nrunning 1 test\n"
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
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertEqual(len(ev["crosscheck"]), 1)
        self.assertIn(f"binary not found: {DEPS}a-1{EXE}", ev["crosscheck"][0])
        self.assertIsNone(ev["targets"][0]["listed"])

    def test_one_missing_binary_among_listed_ones_still_fails_the_step(self):
        self.binary("a-1", 1)
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
                               f"     Running tests/b.rs ({DEPS}b-2{EXE})\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertEqual([c.split(":")[0] for c in ev["crosscheck"]], ["tests/b.rs"])

    def test_a_missing_binary_does_not_replace_a_failing_exit_code(self):
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                               "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 filtered out\n", 101)
        self.assertEqual(rc, 101)
        self.assertIn("binary not found", ev["crosscheck"][0])

    def test_a_running_line_that_names_no_binary_fails_the_step(self):
        rc, ev = self.run_main("     Running tests/a.rs (target/debug/deps/a-1\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertIn("names no binary", ev["crosscheck"][0])

    def test_a_binary_that_cannot_list_fails_the_step(self):
        program(self.bin / "a-1", "sys.exit(2)\n")
        rc, ev = self.run_main(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n")
        self.assertEqual(rc, 1)
        self.assertIn("--list --format terse failed", ev["crosscheck"][0])

    def test_an_unwritable_evidence_dir_is_exit_2(self):
        self.binary("a-1", 1)
        (self.root / "blocker").write_text("", encoding="utf-8")
        cmd = self.command(f"     Running tests/a.rs ({DEPS}a-1{EXE})\nrunning 1 test\n"
                           "test result: ok. 1 passed; 0 failed; 0 ignored; 0 filtered out\n")
        sink = io.StringIO()
        orig = sys.stdout
        try:
            sys.stdout = sink
            rc = tre.main(["--step", "s", "--out", str(self.root / "blocker" / "x"), "--", *cmd])
        finally:
            sys.stdout = orig
        self.assertEqual(rc, 2)

    def test_no_command_is_a_usage_error(self):
        self.assertEqual(tre.main(["--step", "s"]), 2)
        self.assertEqual(tre.main(["--step", "s", "--"]), 2)


if __name__ == "__main__":
    unittest.main()
