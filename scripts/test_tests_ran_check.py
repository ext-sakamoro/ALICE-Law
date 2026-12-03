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
import shutil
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

    def ignored_target(self, attrs: list[str], ledger: str | None):
        """a target tests/i.rs whose tests carry `attrs` (one #[ignore…] per test), and the oracle ledger"""
        meta = package(self.root, ["i"])
        (self.root / "tests").mkdir(exist_ok=True)
        body = "".join(f"#[test]\n{a}\nfn t{k}() {{}}\n" for k, a in enumerate(attrs))
        (self.root / "tests" / "i.rs").write_text(body, encoding="utf-8")
        if ledger is not None:
            (self.root / "docs").mkdir(exist_ok=True)
            (self.root / "docs" / "oracle-status.md").write_text(ledger, encoding="utf-8")
        return meta

    @staticmethod
    def all_ignored(n: int) -> str:
        return (f"     Running tests/i.rs (target/debug/deps/i-1)\n\nrunning {n} tests\n"
                f"test result: ok. 0 passed; 0 failed; {n} ignored; 0 measured\n\n")

    def test_an_all_ignored_target_run_with_include_ignored_is_green(self):
        meta = self.ignored_target(['#[ignore = "slow: cost measurement"]'] * 2, None)
        f, notes = self.verdict(meta, LIB + self.all_ignored(2), ran("tests/i.rs", 2))
        self.assertEqual(f, [])
        self.assertFalse(any("tracked" in n for n in notes), notes)

    def test_an_all_ignored_target_with_ledger_reasons_is_tracked_not_red(self):
        meta = self.ignored_target(['#[ignore = "known defect: X-1 drifts"]', '#[ignore = "src gap: Y-2"]'],
                                   "- `t0` (i.rs) — known defect: X-1 drifts\n- `t1` (i.rs) — src gap: Y-2\n")
        f, notes = self.verdict(meta, LIB + self.all_ignored(2))
        self.assertEqual(f, [])
        self.assertTrue(any("tests/i.rs: tracked" in n for n in notes), notes)

    def wiring(self, rows: list[str]) -> None:
        (self.root / "docs").mkdir(exist_ok=True)
        body = ("| key | what is not wired | closes when |\n|---|---|---|\n"
                + "".join(f"| `{k}` | x | y |\n" for k in rows))
        (self.root / "docs" / "wiring-debt.md").write_text(body, encoding="utf-8")

    def test_a_src_gap_key_that_is_a_wiring_debt_row_is_tracked(self):
        # ALICE-LOL tests/legal_records_oracle.rs: `src gap: legal-records: …`, key row in docs/wiring-debt.md
        meta = self.ignored_target(['#[ignore = "src gap: legal-records: not compiled yet"]'] * 2, None)
        self.wiring(["legal-records"])
        f, notes = self.verdict(meta, LIB + self.all_ignored(2))
        self.assertEqual(f, [])
        self.assertTrue(any("tests/i.rs: tracked" in n for n in notes), notes)

    def test_both_ledger_lookups_missing_is_red(self):
        cases = {
            # a src gap whose key is not a row (and the test is not in oracle-status)
            "src gap key not a row": (['#[ignore = "src gap: legal-records: x"]'] * 2, ["other-key"]),
            # a known defect is tied to oracle-status only: a wiring-debt row of the same word does not track it
            "known defect only in wiring-debt": (['#[ignore = "known defect: legal-records: x"]'] * 2,
                                                 ["legal-records"]),
            # a src gap with no key (prose) and no oracle-status listing
            # a src gap with no `<key>:` (no second colon): the whole reason is not a key, even if it reads like one
            "src gap without a key": (['#[ignore = "src gap: legal-records"]'] * 2, ["legal-records"]),
        }
        for label, (attrs, rows) in cases.items():
            with self.subTest(label):
                for d in ("tests", "docs"):
                    shutil.rmtree(self.root / d, ignore_errors=True)
                meta = self.ignored_target(attrs, None)
                self.wiring(rows)
                f, _ = self.verdict(meta, LIB + self.all_ignored(2))
                self.assertEqual(len(f), 1, f)
                self.assertIn("every test was ignored", f[0])

    def test_any_other_all_ignored_target_is_red(self):
        led = "- `t0` (i.rs) — known defect: X-1\n- `t1` (i.rs) — known defect: X-2\n"
        cases = {
            "a plain reason": (['#[ignore = "slow"]', '#[ignore = "known defect: X-2"]'], led),
            "a bare #[ignore]": (['#[ignore = "known defect: X-1"]', "#[ignore]"], led),
            "a test missing from the ledger": (['#[ignore = "known defect: X-1"]'] * 2,
                                               "- `t0` (i.rs) — known defect: X-1\n"),
            "no ledger at all": (['#[ignore = "known defect: X-1"]'] * 2, None),
            # ignored some other way (a macro, cfg_attr): no reason can be read, so it is not tracked
            "no #[ignore] in the file": (["#[cfg_attr(all(), allow(dead_code))]"] * 2, led),
        }
        for label, (attrs, ledger) in cases.items():
            with self.subTest(label):
                for d in ("tests", "docs"):
                    shutil.rmtree(self.root / d, ignore_errors=True)
                f, _ = self.verdict(self.ignored_target(attrs, ledger), LIB + self.all_ignored(2))
                self.assertEqual(len(f), 1, f)
                self.assertIn("every test was ignored", f[0])

    def test_a_failed_include_ignored_run_does_not_make_it_green(self):
        meta = self.ignored_target(['#[ignore = "slow"]'], None)
        f, _ = self.verdict(meta, LIB + self.all_ignored(1), ran("tests/i.rs", 1, ok=False))
        self.assertEqual(len(f), 1, f)

    @staticmethod
    def gh(job: str, step: str, lines: list[str]) -> str:
        return "".join(f"{job}\t{step}\t2026-12-02T05:00:00.0000000Z {x}\n" for x in lines)

    def test_a_github_log_pairs_running_lines_with_blocks_in_order_not_by_position(self):
        # ALICE-Bridge run 46831864922: stderr's Running lines land inside the lib's stdout block
        log = self.gh("test", "Test", [
            "     Running unittests src/lib.rs (target/debug/deps/p-1)",
            "running 256 tests",
            "     Running tests/a.rs (target/debug/deps/a-1)",
            "     Running tests/b.rs (target/debug/deps/b-1)",
            "test result: ok. 256 passed; 0 failed; 0 ignored",
            "running 6 tests",
            "test result: ok. 6 passed; 0 failed; 0 ignored",
            "running 20 tests",
            "test result: ok. 20 passed; 0 failed; 0 ignored",
            "   Doc-tests p",
            "running 0 tests",
            "test result: ok. 0 passed; 0 failed; 0 ignored",
        ])
        f, _ = self.verdict(package(self.root, ["a", "b"]), log)
        self.assertEqual(f, [])

    def test_a_step_whose_counts_differ_is_unpairable_and_named(self):
        log = self.gh("test", "Test", [
            "     Running tests/a.rs (target/debug/deps/a-1)",
            "     Running tests/b.rs (target/debug/deps/b-1)",
            "running 3 tests",
            "test result: ok. 3 passed; 0 failed; 0 ignored",
        ])
        f, _ = self.verdict(package(self.root, ["a", "b"]), log)
        self.assertTrue(any(x.startswith("test / Test #0: 2 Running") and "cannot be paired" in x for x in f), f)
        # none of its runs is read: from another step, a ran and b did not
        f2, _ = self.verdict(package(self.root, ["a", "b"]),
                             log + self.gh("test", "Other", ["     Running tests/a.rs (x)", "running 1 test",
                                                              "test result: ok. 1 passed; 0 failed"]))
        self.assertTrue(any("cannot be paired" in x for x in f2), f2)
        self.assertTrue(any(x.startswith("tests/b.rs: never ran") for x in f2), f2)

    def test_steps_of_one_job_are_split_at_the_runner_step_line(self):
        # `gh run view --log` names every step UNKNOWN STEP; a wasm runner step prints blocks with no Running line
        log = self.gh("test", "UNKNOWN STEP", [
            "##[group]Run cargo test",
            "     Running tests/a.rs (target/debug/deps/a-1)",
            "running 2 tests",
            "test result: ok. 2 passed; 0 failed",
            "##[group]Run wasmtime run target/x.wasm",
            "running 5 tests",
            "test result: ok. 5 passed; 0 failed",
            "##[group]Run cargo test --test b",
            "running 1 test",
            "     Running tests/b.rs (target/debug/deps/b-1)",
            "test result: ok. 1 passed; 0 failed",
        ])
        f, _ = self.verdict(package(self.root, ["a", "b"]), log)
        self.assertEqual(f, [])

    def test_a_runner_that_prints_no_running_line_is_a_block_by_its_result_line(self):
        # ALICE-Audio run 46830146017, CARGO_TARGET_WASM32_WASIP1_RUNNER=wasmtime: no `running 1 test` line
        lines = ["##[group]Run cargo test --target wasm32-wasip1 --test a",
                 "     Running tests/a.rs (target/wasm32-wasip1/debug/deps/a-1.wasm)",
                 "test every_output_matches_its_pin_on_this_target ... pins compared: 43",
                 "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s"]
        # (the log must be mostly GitHub lines to take the paired reading: no plain LIB lines here)
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("x", "UNKNOWN STEP", lines))
        self.assertEqual(f, [])
        plain = "\n".join(lines[1:]) + "\n"
        f, _ = self.verdict(package(self.root, ["a"]), LIB + plain)
        self.assertEqual(f, [])
        # all ignored under such a runner: counted from the result line, then judged by the all-ignored rule
        ign = lines[:3] + ["test result: ok. 0 passed; 0 failed; 2 ignored; 0 measured"]
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("x", "UNKNOWN STEP", ign))
        self.assertEqual(len(f), 1, f)
        self.assertIn("every test was ignored", f[0])

    def test_a_child_libtest_inside_a_block_is_not_a_block_of_its_own(self):
        # ALICE-Text run 46916318029: the lib's test re-executes the test binary; the child's block sits inside the
        # lib's `running 239 tests` block, then the next target follows
        lines = ["##[group]Run cargo test",
                 "     Running unittests src/lib.rs (target/debug/deps/p-1)",
                 "running 239 tests",
                 "     Running tests/a.rs (target/debug/deps/a-1)",
                 "running 1 test",
                 "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 238 filtered out",
                 "test result: ok. 239 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out",
                 "running 4 tests",
                 "test result: ok. 4 passed; 0 failed; 0 ignored"]
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("t", "UNKNOWN STEP", lines))
        self.assertEqual(f, [])

    def test_a_re_executed_child_inside_a_test_target_block(self):
        # ALICE-Token tests/bincode1_fixtures.rs: a test re-execs current_exe with an inherited stdout
        lines = ["##[group]Run cargo test",
                 "     Running tests/a.rs (target/debug/deps/a-1)",
                 "running 8 tests",
                 "running 1 test",
                 "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 7 filtered out",
                 "     Running tests/b.rs (target/debug/deps/b-1)",
                 "test result: ok. 7 passed; 0 failed; 1 ignored",
                 "running 2 tests",
                 "test result: ok. 2 passed; 0 failed; 0 ignored"]
        f, _ = self.verdict(package(self.root, ["a", "b"]), self.gh("t", "UNKNOWN STEP", lines))
        self.assertEqual(f, [])

    def test_a_failing_parent_is_not_hidden_by_its_passing_child(self):
        # the result that closes the outer block is the parent's own: a child's ok must not stand in for it
        lines = ["##[group]Run cargo test",
                 "     Running tests/a.rs (target/debug/deps/a-1)",
                 "running 8 tests",
                 "running 1 test",
                 "test result: ok. 1 passed; 0 failed; 0 ignored",
                 "test result: FAILED. 7 passed; 1 failed; 0 ignored"]
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("t", "UNKNOWN STEP", lines))
        self.assertEqual(len(f), 1, f)
        self.assertIn("tests/a.rs: no run with tests ended in `test result: ok`", f[0])

    def test_a_child_left_open_makes_the_step_unpairable(self):
        lines = ["##[group]Run cargo test",
                 "     Running tests/a.rs (target/debug/deps/a-1)",
                 "running 8 tests",
                 "running 1 test",
                 "thread 'main' panicked at src/x.rs:1:1"]
        # parent and child both still open at the end of the step: which result belonged to whom is unknown
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("t", "UNKNOWN STEP", lines))
        self.assertTrue(any("cannot be paired" in x for x in f), f)

    def test_a_harness_false_running_line_takes_no_block_when_pairing(self):
        extra = '\n[[test]]\nname = "h"\npath = "tests/h.rs"\nharness = false\n'
        meta = package(self.root, ["h", "a"], extra)
        log = self.gh("test", "Test", [
            "     Running tests/h.rs (target/debug/deps/h-1)",
            "     Running tests/a.rs (target/debug/deps/a-1)",
            "custom runner output",
            "running 2 tests",
            "test result: ok. 2 passed; 0 failed",
        ])
        f, notes = self.verdict(meta, log)
        self.assertEqual(f, [])
        self.assertTrue(any("tests/h.rs: harness = false" in n for n in notes), notes)

    def test_a_binary_that_panics_mid_run_has_no_ok_result(self):
        for log in (self.gh("test", "Test", ["     Running tests/a.rs (target/debug/deps/a-1)", "running 2 tests",
                                              "thread 'main' panicked at src/x.rs:1:1",
                                              "error: test failed, to rerun pass `--test a`"]),
                    "     Running tests/a.rs (target/debug/deps/a-1)\nrunning 2 tests\n"
                    "thread 'main' panicked\nerror: test failed, to rerun pass `--test a`\n"):
            with self.subTest(gh=log.startswith("test\t")):
                # a GitHub log alone (plain LIB lines in front would outnumber it and take the positional reading)
                f, _ = self.verdict(package(self.root, ["a"]), log if log.startswith("test\t") else LIB + log)
                self.assertEqual(len(f), 1, f)
                self.assertIn("tests/a.rs: no run with tests ended in `test result: ok`", f[0])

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


SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"


def ev(step: str, rows: list[tuple[str, int, int, bool]], commit: str | None = SHA, exit_code: int = 0,
       crosscheck: list[str] | None = None, unpaired: list[str] | None = None, failed: list[str] | None = None) -> dict:
    """an evidence file as tests_ran_evidence.py writes it; rows are (path, count, executed, ok)"""
    return {"step": step, "commit": commit, "run": "1", "command": ["cargo", "test"], "exit": exit_code,
            "targets": [{"path": p, "binary": "target/debug/deps/x", "count": c, "executed": e, "ignored": 0,
                         "filtered": 0, "ok": ok, "listed": c} for p, c, e, ok in rows],
            "failed": failed or [], "unpaired": unpaired or [], "crosscheck": crosscheck or []}


class EvidenceVerdict(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.targets = trc.targets_from_metadata(package(self.root, ["a", "b"]))

    def tearDown(self):
        self.tmp.cleanup()

    def verdict(self, *files: dict, commit: str = SHA):
        return trc.check_evidence(self.targets, [(f"s{i}.json", e) for i, e in enumerate(files)], commit)

    def test_every_target_in_the_evidence_of_the_judged_commit_is_green(self):
        f, _ = self.verdict(ev("default", [("src/lib.rs", 5, 5, True), ("tests/a.rs", 3, 3, True)]),
                            ev("ffi", [("tests/b.rs", 1, 1, True)]))
        self.assertEqual(f, [])

    def test_evidence_made_on_another_commit_does_not_count(self):
        # a stale artifact (an earlier run) or another repository's: its targets are not read at all
        f, _ = self.verdict(ev("default", [("tests/a.rs", 3, 3, True), ("tests/b.rs", 1, 1, True)], commit=OTHER))
        self.assertTrue(any("stale or foreign" in x for x in f), f)
        self.assertTrue(any("tests/a.rs: never ran" in x for x in f), f)

    def test_evidence_with_no_commit_does_not_count(self):
        f, _ = self.verdict(ev("default", [("tests/a.rs", 3, 3, True), ("tests/b.rs", 1, 1, True)], commit=None))
        self.assertTrue(any("(none)" in x and "stale or foreign" in x for x in f), f)

    def test_the_commit_compare_ignores_case_but_not_length(self):
        rows = [("tests/a.rs", 3, 3, True), ("tests/b.rs", 1, 1, True)]
        self.assertEqual(self.verdict(ev("d", rows, commit=SHA.upper()))[0], [])
        self.assertTrue(self.verdict(ev("d", rows, commit=SHA[:12]))[0])
        f, _ = self.verdict(ev("d", rows), commit=SHA[:12])  # a short sha to judge by is refused, not prefix-matched
        self.assertIn("not a full sha", f[0])

    def test_a_file_with_no_target_is_not_run(self):
        f, _ = self.verdict(ev("default", [("tests/a.rs", 3, 3, True), ("tests/b.rs", 1, 1, True)]), ev("empty", []))
        self.assertEqual(f, ["s1.json: step empty holds no test target (its command ran no test binary)"])

    def test_a_non_zero_exit_a_crosscheck_or_an_unpaired_entry_fails(self):
        rows = [("tests/a.rs", 3, 3, True), ("tests/b.rs", 1, 1, True)]
        for kw, word in ((dict(exit_code=101), "exited 101"), (dict(crosscheck=["x: ran 1 != 2"]), "cross-check"),
                         (dict(unpaired=["tests/c.rs"]), "unpaired")):
            with self.subTest(word=word):
                f, _ = self.verdict(ev("d", rows, **kw))
                self.assertEqual(len(f), 1, f)
                self.assertIn(word, f[0])

    def test_a_target_missing_from_every_file_fails_by_name(self):
        f, _ = self.verdict(ev("d", [("tests/a.rs", 3, 3, True)]))
        self.assertEqual(len(f), 1)
        self.assertIn("tests/b.rs: never ran", f[0])

    def test_a_failed_or_empty_run_is_not_evidence(self):
        f, _ = self.verdict(ev("d", [("tests/a.rs", 3, 2, False), ("tests/b.rs", 0, 0, True)]))
        self.assertEqual(len(f), 2, f)

    def test_no_file_or_a_file_that_is_not_evidence(self):
        self.assertEqual(trc.check_evidence(self.targets, [], SHA)[0], ["no evidence file given: nothing was read"])
        f, _ = self.verdict({"step": "x"})
        self.assertIn("not an evidence file", f[0])

    def test_main_reads_evidence_files_and_needs_the_commit(self):
        m = self.root / "meta.json"
        m.write_text(json.dumps(package(self.root, ["a"])), encoding="utf-8")
        good, old, junk = self.root / "good.json", self.root / "old.json", self.root / "junk.json"
        good.write_text(json.dumps(ev("d", [("tests/a.rs", 1, 1, True)])), encoding="utf-8")
        old.write_text(json.dumps(ev("d", [("tests/a.rs", 1, 1, True)], commit=OTHER)), encoding="utf-8")
        junk.write_text("not json", encoding="utf-8")
        base = ["--metadata", str(m), "--evidence"]
        self.assertEqual(trc.main([*base, "--commit", SHA, str(good)]), 0)
        self.assertEqual(trc.main([*base, "--commit", SHA, str(old)]), 1)
        self.assertEqual(trc.main([*base, "--commit", SHA, str(junk)]), 1)
        self.assertEqual(trc.main([*base, str(good)]), 2)  # no commit to judge by


if __name__ == "__main__":
    unittest.main()
