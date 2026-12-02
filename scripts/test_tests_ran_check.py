#!/usr/bin/env python3
"""Tests of scripts/tests_ran_check.py: what counts as a test target having run.

Each case builds a package (cargo metadata JSON and its Cargo.toml) and logs as cargo prints them,
then checks the verdict. The logs are copied from real runs: a GitHub log line carries
`job<TAB>step<TAB>timestamp `, a local one ANSI colour, a Windows one `tests\\x.rs`.

    python3 scripts/test_tests_ran_check.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("trc", HERE / "tests_ran_check.py")
trc = importlib.util.module_from_spec(spec)
sys.modules["trc"] = trc  # (dataclasses look the module up while the class is made)
spec.loader.exec_module(trc)


def package(root: Path, tests: list[str], manifest_extra: str = "", member: str = "") -> dict:
    """cargo metadata of one package at root/member with test targets `tests` (file stems under tests/)"""
    pkg_dir = root / member if member else root
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "Cargo.toml").write_text('[package]\nname = "p"\nversion = "0.1.0"\n' + manifest_extra,
                                        encoding="utf-8")
    targets = [{"name": "p", "kind": ["lib"], "src_path": str(pkg_dir / "src" / "lib.rs")}]
    targets += [{"name": t, "kind": ["test"], "src_path": str(pkg_dir / "tests" / f"{t}.rs")} for t in tests]
    return {"workspace_root": str(root), "workspace_members": ["p 0.1.0"],
            "packages": [{"id": "p 0.1.0", "manifest_path": str(pkg_dir / "Cargo.toml"), "targets": targets}]}


def ran(path: str, n: int, ok: bool = True) -> str:
    return (f"     Running {path} (target/debug/deps/x-0123)\n\nrunning {n} tests\n"
            f"test result: {'ok' if ok else 'FAILED'}. {n} passed; 0 failed; 0 ignored; 0 measured\n\n")


LIB = ran("unittests src/lib.rs", 5)


class Verdict(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def verdict(self, meta: dict, *logs: str):
        return trc.check(trc.targets_from_metadata(meta), list(logs))

    def test_every_target_ran(self):
        f, _ = self.verdict(package(self.root, ["a", "b"]), LIB + ran("tests/a.rs", 3) + ran("tests/b.rs", 1))
        self.assertEqual(f, [])

    def test_a_target_absent_from_the_logs_fails_by_name(self):
        f, _ = self.verdict(package(self.root, ["a", "b"]), LIB + ran("tests/a.rs", 3))
        self.assertEqual(len(f), 1)
        self.assertIn("tests/b.rs: never ran", f[0])

    def test_only_unittests_ran_names_every_test_file(self):
        # the shape of a `cargo test --lib` step: the lib ran, no tests/ file did
        f, _ = self.verdict(package(self.root, ["a", "b"]), LIB)
        self.assertEqual(sorted(x.split(":")[0] for x in f), ["tests/a.rs", "tests/b.rs"])

    def test_no_running_line_at_all_fails(self):
        f, _ = self.verdict(package(self.root, ["a"]), "   Compiling p v0.1.0\n    Finished\n")
        self.assertEqual(len(f), 1)
        self.assertIn("nothing was read", f[0])
        f, _ = self.verdict(package(self.root, ["a"]))
        self.assertIn("nothing was read", f[0])

    def test_a_target_with_zero_tests_in_every_run_fails(self):
        # a #![cfg(feature = "x")] file built without x: it runs, with 0 tests
        f, _ = self.verdict(package(self.root, ["a"]), LIB + ran("tests/a.rs", 0))
        self.assertIn("ran 0 tests in every run", f[0])
        # one run with its feature on is enough
        f, _ = self.verdict(package(self.root, ["a"]), LIB + ran("tests/a.rs", 0), ran("tests/a.rs", 4))
        self.assertEqual(f, [])

    def test_a_failed_run_is_not_evidence(self):
        f, _ = self.verdict(package(self.root, ["a"]), LIB + ran("tests/a.rs", 2, ok=False))
        self.assertIn("test result: ok", f[0])

    def test_github_prefix_ansi_and_windows_paths_are_read(self):
        gh = "".join(f"test (ubuntu)\tTest\t2026-12-02T05:00:00.0000000Z {line}\n"
                     for line in ran("tests/a.rs", 2).splitlines())
        ansi = "\x1b[1m\x1b[92m     Running\x1b[0m tests\\b.rs (target\\debug\\deps\\b.exe)\nrunning 1 test\n" \
               "test result: ok. 1 passed; 0 failed\n"
        f, _ = self.verdict(package(self.root, ["a", "b"]), gh, ansi)
        self.assertEqual(f, [])

    def test_a_wasm_bindgen_runner_line_inside_the_section_is_not_its_end(self):
        log = ("     Running tests/w.rs (target/wasm32-unknown-unknown/debug/deps/w-1.wasm)\n"
               "Running headless tests in Chrome on `http://127.0.0.1:33903/`\n"
               "running 18 tests\n"
               "test result: ok. 18 passed; 0 failed; 0 ignored; 0 filtered out; finished in 0.42s\n")
        f, _ = self.verdict(package(self.root, ["w"]), LIB + log)
        self.assertEqual(f, [])

    def test_doc_tests_end_the_section_before_their_own_count(self):
        # the target printed no count of its own: the doc-tests' count after `Doc-tests` is not the target's
        log = ("     Running tests/a.rs (target/debug/deps/a-1)\n"
               "   Doc-tests p\n\nrunning 3 tests\ntest result: ok. 3 passed\n")
        f, _ = self.verdict(package(self.root, ["a"]), LIB + log)
        self.assertIn("ran 0 tests in every run", f[0])

    def test_harness_false_counts_its_running_line_and_is_marked(self):
        extra = '\n[[test]]\nname = "h"\npath = "tests/h.rs"\nharness = false\n'
        meta = package(self.root, ["h"], extra)
        log = LIB + "     Running tests/h.rs (target/debug/deps/h-1)\ncustom runner output\n"
        f, notes = self.verdict(meta, log)
        self.assertEqual(f, [])
        self.assertTrue(any("harness = false" in n for n in notes), notes)
        f, _ = self.verdict(meta, log + "error: test failed, to rerun pass `--test h`\n")
        self.assertIn("harness = false target failed", f[0])
        f, _ = self.verdict(meta, LIB)
        self.assertIn("never ran", f[0])

    def test_a_workspace_member_matches_its_path_from_either_root(self):
        meta = package(self.root, ["a"], member="crates/m")
        self.assertEqual(self.verdict(meta, LIB + ran("crates/m/tests/a.rs", 1))[0], [])
        self.assertEqual(self.verdict(meta, LIB + ran("tests/a.rs", 1))[0], [])

    def test_a_package_outside_the_workspace_members_is_not_listed(self):
        meta = package(self.root, ["a"])
        meta["workspace_members"] = ["other 0.1.0"]
        self.assertEqual(trc.targets_from_metadata(meta), [])

    def test_the_command_line(self):
        meta = package(self.root, ["a"])
        m = self.root / "meta.json"
        m.write_text(json.dumps(meta), encoding="utf-8")
        good, bad = self.root / "good.log", self.root / "bad.log"
        good.write_text(LIB + ran("tests/a.rs", 1), encoding="utf-8")
        bad.write_text(LIB, encoding="utf-8")
        self.assertEqual(trc.main(["--metadata", str(m), str(good)]), 0)
        self.assertEqual(trc.main(["--metadata", str(m), str(bad)]), 1)
        self.assertEqual(trc.main(["--metadata", str(m), str(self.root / "missing.log")]), 1)
        none = package(self.root / "empty", [])
        m.write_text(json.dumps(none), encoding="utf-8")
        self.assertEqual(trc.main(["--metadata", str(m), str(bad)]), 0)


if __name__ == "__main__":
    unittest.main()
