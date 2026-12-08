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
        return trc.check(trc.targets_from_metadata(meta), list(logs), trc.no_harness_paths(meta))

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

    def test_a_wasm_bindgen_no_tests_line_is_a_zero_test_block(self):
        # ALICE-Zip run 47962331865 (job Browser entry): the lib has no tests; under wasm-bindgen-test-runner its
        # binary prints only `no tests to run!`, no `running N tests` / `test result:` block
        lines = ["##[group]Run cargo test --target wasm32-unknown-unknown",
                 "     Running unittests src/lib.rs (target/wasm32-unknown-unknown/debug/deps/p-1.wasm)",
                 "no tests to run!",
                 "     Running tests/a.rs (target/wasm32-unknown-unknown/debug/deps/a-1.wasm)",
                 "running 2 tests",
                 "test result: ok. 2 passed; 0 failed; 0 ignored"]
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("x", "UNKNOWN STEP", lines))
        # the step pairs (without the rule it is unpairable: 2 Running lines, 1 block) and the lib reads as a run
        # of 0 tests that ended ok
        self.assertEqual(f, [])
        runs, _, unpairable = trc.read_runs(self.gh("x", "UNKNOWN STEP", lines))
        self.assertEqual(unpairable, [])
        self.assertEqual([(r.path, r.count, r.ok) for r in runs], [("src/lib.rs", 0, True), ("tests/a.rs", 2, True)])
        # inside an open block the line is a child's output, not a block of its own
        inner = lines[:2] + ["running 1 test", "no tests to run!", "test result: ok. 1 passed; 0 failed"] + lines[3:]
        f, _ = self.verdict(package(self.root, ["a"]), self.gh("x", "UNKNOWN STEP", inner))
        self.assertEqual(f, [])
        # the plain (local) reading takes it too
        f, _ = self.verdict(package(self.root, ["a"]), "\n".join(lines[1:]) + "\n" + LIB)
        self.assertEqual(f, [])
        runs, _, _ = trc.read_runs("\n".join(lines[1:]) + "\n")
        self.assertEqual([(r.path, r.count, r.ok) for r in runs], [("src/lib.rs", 0, True), ("tests/a.rs", 2, True)])
        runs, _, _ = trc.read_runs("\n".join(inner[1:]) + "\n")
        self.assertEqual([(r.path, r.count, r.ok) for r in runs], [("src/lib.rs", 1, True), ("tests/a.rs", 2, True)])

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

    def test_a_harness_false_bench_running_line_takes_no_block_when_pairing(self):
        # ALICE-Physics bench-gate: `cargo bench --bench instruction_counts`, a `[[bench]] harness = false` target, prints
        # cargo's Running line and its own runner's report, never a `running N tests` block
        extra = '\n[[bench]]\nname = "ic"\npath = "benches/ic.rs"\nharness = false\n'
        meta = package(self.root, ["a"], extra)
        meta["packages"][0]["targets"].append(
            {"name": "ic", "kind": ["bench"], "src_path": str(self.root / "benches" / "ic.rs")})
        log = self.gh("bench", "Measure", [
            "     Running benches/ic.rs (target/release/deps/ic-1)",
            "ic::group::case Instructions: 1234",
        ]) + self.gh("test", "Test", [
            "     Running tests/a.rs (target/debug/deps/a-1)",
            "running 2 tests",
            "test result: ok. 2 passed; 0 failed",
        ])
        f, _ = self.verdict(meta, log)
        self.assertEqual(f, [])
        # a bench with the default harness still prints a block and pairs with it; without the block it is unpairable
        meta2 = package(self.root, ["a"])
        meta2["packages"][0]["targets"].append(
            {"name": "ic", "kind": ["bench"], "src_path": str(self.root / "benches" / "ic.rs")})
        f2, _ = self.verdict(meta2, log)
        self.assertTrue(any(x.startswith("bench / Measure #0: 1 Running") for x in f2), f2)

    def test_harness_false_is_read_for_lib_bin_and_example_targets_too(self):
        extra = ('\n[lib]\nharness = false\n[[bin]]\nname = "tool"\npath = "src/main.rs"\nharness = false\n'
                 '[[example]]\nname = "demo"\ntest = true\nharness = false\n')
        meta = package(self.root, [], extra)
        meta["packages"][0]["targets"] += [
            {"name": "tool", "kind": ["bin"], "src_path": str(self.root / "src" / "main.rs")},
            {"name": "demo", "kind": ["example"], "src_path": str(self.root / "examples" / "demo.rs")}]
        self.assertEqual(trc.no_harness_paths(meta) >= {"src/lib.rs", "src/main.rs", "examples/demo.rs"}, True,
                         trc.no_harness_paths(meta))
        # a target named like a harness = false one of another kind is not taken for it
        meta3 = package(self.root, [], '\n[[bench]]\nname = "x"\nharness = false\n')
        meta3["packages"][0]["targets"].append(
            {"name": "x", "kind": ["test"], "src_path": str(self.root / "tests" / "x.rs")})
        self.assertNotIn("tests/x.rs", trc.no_harness_paths(meta3))

    def kat(self, lines: list[str], step: str = "Run the frozen script") -> list[str]:
        # a frozen-script binary run directly under faketime, so cargo prints no Running line
        meta = package(self.root, ["kat_session", "a"])
        log = self.gh("kat", step, ["##[group]Run set -o pipefail", "  run-kat.sh", "##[endgroup]"] + lines)
        log += self.gh("test", "Test", ["     Running tests/a.rs (target/debug/deps/a-1)", "running 1 test",
                                        "test result: ok. 1 passed; 0 failed"])
        f, _ = self.verdict(meta, log)
        return f

    def test_a_tests_ran_marker_with_a_passing_result_is_a_run_of_its_target(self):
        f = self.kat(["tests-ran: tests/kat_session.rs", "running 3 tests", "test kat::a ... ok",
                      "test result: ok. 3 passed; 0 failed; 0 ignored"])
        self.assertEqual(f, [])
        # the plain (one pipe) reading takes it too
        meta = package(self.root, ["kat_session"])
        f, _ = self.verdict(meta, "tests-ran: tests/kat_session.rs\nrunning 3 tests\n"
                                  "test result: ok. 3 passed; 0 failed; 0 ignored\n")
        self.assertEqual(f, [])

    def test_a_tests_ran_marker_with_no_result_line_fails(self):
        f = self.kat(["tests-ran: tests/kat_session.rs", "thread 'main' panicked"])
        self.assertTrue(any("tests-ran: tests/kat_session.rs" in x and "N > 0" in x for x in f), f)
        self.assertTrue(any(x.startswith("tests/kat_session.rs: never ran") for x in f), f)

    def test_a_tests_ran_marker_whose_result_passed_none_fails(self):
        f = self.kat(["tests-ran: tests/kat_session.rs", "running 0 tests",
                      "test result: ok. 0 passed; 0 failed; 0 ignored"])
        self.assertTrue(any("tests-ran: tests/kat_session.rs" in x and "N > 0" in x for x in f), f)
        f = self.kat(["tests-ran: tests/kat_session.rs", "running 3 tests",
                      "test result: FAILED. 2 passed; 1 failed; 0 ignored"])
        self.assertTrue(any("tests-ran: tests/kat_session.rs" in x for x in f), f)

    def test_a_tests_ran_marker_naming_no_test_target_fails(self):
        f = self.kat(["tests-ran: tests/nope.rs", "running 3 tests",
                      "test result: ok. 3 passed; 0 failed; 0 ignored"])
        self.assertTrue(any("tests-ran: tests/nope.rs" in x and "no test target" in x for x in f), f)

    def test_a_tests_ran_marker_takes_only_the_result_before_the_next_marker_or_running_line(self):
        # the result after a cargo Running line is that target's, not the marker's
        f = self.kat(["tests-ran: tests/kat_session.rs",
                      "     Running tests/a.rs (target/debug/deps/a-1)", "running 1 test",
                      "test result: ok. 1 passed; 0 failed"])
        self.assertTrue(any("tests-ran: tests/kat_session.rs" in x for x in f), f)
        f = self.kat(["tests-ran: tests/kat_session.rs", "tests-ran: tests/a.rs", "running 3 tests",
                      "test result: ok. 3 passed; 0 failed; 0 ignored"])
        self.assertTrue(any("tests-ran: tests/kat_session.rs" in x for x in f), f)

    def test_a_tests_ran_marker_in_the_step_command_text_is_not_read(self):
        # the lines between `##[group]Run` and `##[endgroup]` are the command GitHub echoes, not output
        meta = package(self.root, ["kat_session"])
        log = self.gh("kat", "Run", ["##[group]Run cat <<EOF", "tests-ran: tests/kat_session.rs",
                                     "test result: ok. 3 passed; 0 failed", "##[endgroup]"])
        f, _ = self.verdict(meta, log)
        self.assertFalse(f == [], f)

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


if __name__ == "__main__":
    unittest.main()
