#!/usr/bin/env python3
"""Every test target of a repository ran: read from the cargo logs, not from the workflows.

A workflow can name `cargo test --lib`, a wrapper script, or a feature set that compiles a test
file to an empty binary; reading the workflow text cannot tell what ran. This reads what cargo
printed instead. The test targets come from `cargo metadata --no-deps` (every target of kind
"test", so `[[test]]` entries with their own path and `autotests = false` count, and helper
directories under tests/ do not). Each target must appear in some log as

    Running <its src_path> (<binary>)

followed by `running N tests` with N > 0 and `test result: ok`. A target with `harness = false`
prints no `running N tests`; its evidence is the `Running` line and no
"error: test failed, to rerun pass `--test <name>`" for it, and it is marked so in the output.
Any other target with `harness = false` in its manifest (`[lib]`, `[[bin]]`, `[[bench]]`, `[[example]]`) is not
required to run, but its `Running` line (`cargo bench` of a `[[bench]] harness = false`) takes no block either.

A runner that starts a test binary itself, not through cargo, prints `tests-ran: <file>.rs` alone on a line
before it; the first `test result:` after the marker, before the next marker or `Running` line, must be `ok`
with N > 0 passed and is that target's run. A marker with no such line, or naming no test target, is a failure.
In a GitHub log a marker inside the step's echoed command (`##[group]Run` to `##[endgroup]`) is not read.

Fails (exit 1) on: a target with no `Running` line in any log, a target whose every run had
0 tests (a feature-gated file built empty), a harness target with no `test result: ok`, a failed
harness = false target, and logs with no `Running` line at all (nothing was read). A target whose every run ignored
all its tests (`0 passed; 0 failed; N ignored`) counts as run only when some run executed them (--ignored /
--include-ignored, passed); otherwise it is "tracked" (a note, counted on the summary line, not a failure) when every
#[ignore] of its file reads "known defect: …" or "src gap: …" and its test is listed in docs/oracle-status.md, and a
failure in every other case. A package
with no test target prints that and exits 0: there is nothing that should have run.

The logs may carry ANSI colour, GitHub's `job<TAB>step<TAB>timestamp ` prefix, and Windows
paths (`tests\\x.rs`). A GitHub log keeps stdout and stderr on separate pipes, so a `Running`
line (stderr) lands anywhere relative to its `running N tests` block (stdout); such a log is read
per (job, step) by pairing the two sequences in order (harness = false targets take no block), and a
step whose counts differ is a failure naming the step (cargo test with 2>&1 there makes it pairable).

    python3 scripts/tests_ran_check.py [--root DIR] [--metadata FILE] LOG [LOG ...]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
RUNNING = re.compile(r"\bRunning (unittests )?(\S+\.rs) \(")
# a target's section ends at the next `Running <file>.rs (` (RUNNING, read first) or at `Doc-tests`; any other line
# starting "Running" belongs to the section: wasm-bindgen's runner prints "Running headless tests in Chrome on ..."
# between cargo's Running line and "running N tests" (ALICE-OS-Keystore web.yml, 2026-11-30)
SECTION_END = re.compile(r"\bDoc-tests ")
COUNT = re.compile(r"\brunning (\d+) tests?\b")
RESULT = re.compile(r"\btest result: (ok|FAILED)\.")
# wasm-bindgen-test-runner prints this alone, and no `running N tests` / `test result:` block, for a test binary
# with no tests (ALICE-Zip run 47962331865, `cargo test --target wasm32-unknown-unknown`: the lib's unittests):
# it is that binary's block, 0 tests that ran ok
NO_TESTS = re.compile(r"(?:^|\s)no tests to run!\s*$")
# a runner that starts a test binary itself (not through cargo, so no `Running` line: a frozen-script binary run under
# faketime) prints this line, alone, before it; the binary's own `test result: ok. N passed` (N > 0) that follows it,
# before the next marker or `Running` line, is that target's run
MARKER = re.compile(r"^tests-ran: (\S+\.rs)\s*$")
GH_END = re.compile(r"^##\[endgroup\]")
PASSED = re.compile(r"\b(\d+) passed\b")
FAILED_N = re.compile(r"\b(\d+) failed\b")
IGNORED_N = re.compile(r"\b(\d+) ignored\b")
IGNORE_ATTR = re.compile(r"#\[ignore\b(?:\s*=\s*\"([^\"]*)\")?")
FN = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)")
TRACKED_REASON = ("known defect:", "src gap:")
LEDGER = "docs/oracle-status.md"
WIRING_DEBT = "docs/wiring-debt.md"  # the ledger of "src gap: <key>: …" ignores: a `| `<key>` | … |` row
# a GitHub log line: `<job>\t<step>\t<timestamp> <text>`; its stdout and stderr come through separate pipes, so a
# target's `Running` line (cargo, stderr) can land anywhere relative to its `running N tests` block (the test binary,
# stdout): ALICE-Bridge run 46831864922 shows `Running tests/integration_tests.rs` inside the lib's 256-test output
# the runner writes `##[group]Run <command>` at the start of each step, in order with both streams; `gh run view
# --log` names every step "UNKNOWN STEP", so this line is what separates the steps of a job
GH_STEP = re.compile(r"^##\[group\]Run ")
GH_LINE = re.compile(r"^([^\t]*)\t([^\t]*)\t\d{4}-\d\d-\d\dT[0-9:.]+Z ?(.*)$")
RERUN = re.compile(r"error: test failed, to rerun pass `--test ([^`]+)`")


@dataclass
class Target:
    name: str
    paths: set[str]          # the src_path as cargo may print it (from the workspace root / the package)
    harness: bool
    src: Path | None = None  # the file itself (its #[ignore] reasons are read for an all-ignored target)
    ledger: Path | None = None  # the workspace's oracle ledger (docs/oracle-status.md)


@dataclass
class Run:
    path: str
    count: int | None = None
    ok: bool = False
    executed: int = 0        # passed + failed of its `test result:` line (ignored tests are counted, not run)
    marked: bool = False     # read from a `tests-ran:` marker, not from a cargo Running line


def _norm(p: str) -> str:
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def targets_from_metadata(meta: dict) -> list[Target]:
    root = PurePosixPath(_norm(meta["workspace_root"]))
    members = set(meta.get("workspace_members") or [])
    out = []
    for pkg in meta["packages"]:
        if members and pkg["id"] not in members:
            continue
        manifest = Path(pkg["manifest_path"])
        pkg_dir = PurePosixPath(_norm(str(manifest.parent)))
        no_harness = set()
        try:
            data = tomllib.loads(manifest.read_text(encoding="utf-8"))
            for t in data.get("test", []):
                if t.get("harness") is False and "name" in t:
                    no_harness.add(t["name"])
        except (OSError, tomllib.TOMLDecodeError):
            pass  # no manifest to read: every target counts as a harness target (the stricter reading)
        for t in pkg["targets"]:
            if "test" not in t["kind"]:
                continue
            src = PurePosixPath(_norm(t["src_path"]))
            paths = set()
            for base in (root, pkg_dir):
                try:
                    paths.add(str(src.relative_to(base)))
                except ValueError:
                    pass
            paths.add(str(src))
            out.append(Target(t["name"], paths, t["name"] not in no_harness, Path(t["src_path"]),
                              Path(meta["workspace_root"]) / LEDGER))
    return out


# the manifest section that sets `harness` for each kind cargo metadata names a target with
SECTION_OF_KIND = {"bin": "bin", "test": "test", "bench": "bench", "example": "example"}


def _section(kinds: list[str]) -> str:
    """the manifest section of a target from its cargo metadata kinds: every library kind (lib, rlib, cdylib,
    proc-macro, ...) is `[lib]`"""
    for k in kinds:
        if k in SECTION_OF_KIND:
            return SECTION_OF_KIND[k]
    return "lib"


def no_harness_paths(meta: dict) -> frozenset[str]:
    """the paths (as cargo may print them) of every target, of any kind, with `harness = false` in its manifest:
    `[lib]`, `[[bin]]`, `[[test]]`, `[[bench]]` and `[[example]]`; cargo prints a `Running` line for each it runs
    (`cargo bench` runs a `[[bench]]`, `cargo test --examples` an example with `test = true`) and such a binary
    prints its own report, never a `running N tests` block, so its line must not wait for one when pairing (an
    ALICE-Physics `[[bench]] harness = false` read as a harness target left its bench steps unpairable)"""
    root = PurePosixPath(_norm(meta["workspace_root"]))
    members = set(meta.get("workspace_members") or [])
    out: set[str] = set()
    for pkg in meta["packages"]:
        if members and pkg["id"] not in members:
            continue
        manifest = Path(pkg["manifest_path"])
        pkg_dir = PurePosixPath(_norm(str(manifest.parent)))
        try:
            data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue  # no manifest to read: no target is taken as harness = false (the stricter reading)
        off: set[tuple[str, str | None]] = set()
        lib = data.get("lib")
        if isinstance(lib, dict) and lib.get("harness") is False:
            off.add(("lib", None))
        for section in SECTION_OF_KIND.values():
            for t in data.get(section, []):
                if isinstance(t, dict) and t.get("harness") is False and "name" in t:
                    off.add((section, t["name"]))
        for t in pkg["targets"]:
            section = _section(t["kind"])
            if (section, None if section == "lib" else t["name"]) not in off:
                continue
            src = PurePosixPath(_norm(t["src_path"]))
            for base in (root, pkg_dir):
                try:
                    out.add(str(src.relative_to(base)))
                except ValueError:
                    pass
            out.add(str(src))
    return frozenset(out)


def take_marked(body: list[str], gh: bool) -> tuple[list[Run], list[str], list[str]]:
    """(runs, findings, the other lines): each `tests-ran: <file>.rs` marker line with the lines after it up to the
    next marker or cargo `Running` line; the first `test result:` there must be ok with N > 0 passed, else a finding
    and no run. In a GitHub log the lines from `##[group]Run` to `##[endgroup]` are the command the runner echoes,
    not output, so a marker there is not read (a marker is what the runner printed, never the command's text)"""
    runs: list[Run] = []
    findings: list[str] = []
    rest: list[str] = []
    cur: tuple[str, list[str]] | None = None
    in_cmd = False

    def close() -> None:
        if cur is None:
            return
        path, window = cur
        res = next((x for x in window if RESULT.search(x)), None)
        passed = PASSED.search(res) if res else None
        if res is None or RESULT.search(res).group(1) != "ok" or not passed or int(passed.group(1)) == 0:
            findings.append(f"tests-ran: {path}: no `test result: ok. N passed` with N > 0 after the marker "
                            "(before the next marker or Running line)")
            return
        runs.append(Run(path, count=result_count(res), ok=True,
                        executed=sum(int(m.group(1)) for m in (PASSED.search(res), FAILED_N.search(res)) if m),
                        marked=True))

    for line in body:
        if gh and GH_STEP.match(line):
            in_cmd = True
        elif gh and GH_END.match(line):
            in_cmd = False
        m = None if in_cmd else MARKER.match(line)
        if m:
            close()
            cur = (_norm(m.group(1)), [])
            continue
        if cur is not None and RUNNING.search(line):
            close()
            cur = None
        if cur is not None:
            cur[1].append(line)
        else:
            rest.append(line)
    close()
    return runs, findings, rest


def read_runs(text: str, no_harness: frozenset[str] = frozenset()) -> tuple[list[Run], set[str], list[str]]:
    """(runs, targets named by `error: test failed, to rerun pass --test`, unpairable steps)

    A GitHub log is read per (job, step): the step's stderr sequence (`Running <file>.rs`, `Doc-tests`) is paired in
    order with its stdout sequence of `running N tests` … `test result:` blocks, skipping the Running lines of
    harness = false targets (`no_harness`: their paths), which print no block. A step whose two counts differ is
    unpairable: it is named and none of its runs is read. Any other log (one 2>&1 pipe: the order is the order
    written) is read by position."""
    lines = [ANSI.sub("", raw) for raw in text.splitlines()]
    gh = [GH_LINE.match(x) for x in lines]
    if lines and sum(1 for m in gh if m) * 2 > len(lines):
        return read_runs_paired(gh, no_harness)
    marked, marker_findings, lines = take_marked(lines, gh=False)
    runs, failed = read_runs_positional(lines)
    return marked + runs, failed, marker_findings


def read_runs_paired(gh: list, no_harness: frozenset[str]) -> tuple[list[Run], set[str], list[str]]:
    steps: dict[tuple[str, str, int], list[str]] = {}
    nth: dict[tuple[str, str], int] = {}
    for m in gh:
        if not m:
            continue
        key = (m.group(1), m.group(2))
        body = ANSI.sub("", m.group(3))
        if GH_STEP.match(body):
            nth[key] = nth.get(key, 0) + 1
        steps.setdefault((*key, nth.get(key, 0)), []).append(body)
    runs: list[Run] = []
    failed: set[str] = set()
    unpairable: list[str] = []
    for (job, step, n), body in steps.items():
        marked, marker_findings, body = take_marked(body, gh=True)
        runs += marked
        unpairable += [f"{job} / {step} #{n}: {x}" for x in marker_findings]
        events: list[Run | None] = []   # a Run per harness target's Running line, None for Doc-tests
        blocks: list[Run] = []          # the top-level blocks: (count, ok, executed) carried on a placeholder Run
        stack: list[Run] = []           # open `running N tests` blocks; a test binary may run a child libtest
        unbalanced = False
        for line in body:
            f = RERUN.search(line)
            if f:
                failed.add(f.group(1))
            m = RUNNING.search(line)
            if m:
                path = _norm(m.group(2))
                if path not in no_harness:
                    events.append(Run(path))
                else:
                    runs.append(Run(path))  # harness = false: its Running line is the evidence
                continue
            if SECTION_END.search(line):
                events.append(None)
                continue
            c = COUNT.search(line)
            if c:
                # a block opens on `running N tests`; one that opens inside another is a child libtest the test
                # re-executed (ALICE-Text run 46916318029: `running 1 test` inside the lib's `running 239 tests`),
                # read in order on stdout, and only the outermost blocks pair with Running lines
                blk = Run("", count=int(c.group(1)))
                if not stack:
                    blocks.append(blk)
                stack.append(blk)
                continue
            if not stack and NO_TESTS.search(line):
                blocks.append(Run("", count=0, ok=True))
                continue
            r = RESULT.search(line)
            if r:
                if stack:
                    blk = stack.pop()
                else:
                    # no open block: a runner such as wasmtime printed no `running N tests` (ALICE-Audio run
                    # 46830146017); the result line is a block of its own, counted from passed + failed + ignored
                    blk = Run("", count=result_count(line))
                    blocks.append(blk)
                blk.ok = r.group(1) == "ok"
                blk.executed = sum(int(x.group(1)) for x in (PASSED.search(line), FAILED_N.search(line)) if x)
        # a child left open is a binary that stopped mid-run inside another (its parent's result is not its own)
        if len(stack) > 1:
            unbalanced = True
        if not events:
            continue  # no cargo Running line: a binary run on its own (a wasm runner), not a cargo test step
        if unbalanced or len(events) != len(blocks):
            unpairable.append(f"{job} / {step} #{n}: {len(events)} Running / Doc-tests line(s) and {len(blocks)} "
                              "`running N tests` block(s) cannot be paired (run cargo test with 2>&1 in this step)")
            continue
        for e, b in zip(events, blocks):
            if e is not None:
                e.count, e.ok, e.executed = b.count, b.ok, b.executed
                runs.append(e)
    return runs, failed, unpairable


def result_count(line: str) -> int:
    """passed + failed + ignored of a `test result:` line: the count when no `running N tests` line was printed"""
    return sum(int(m.group(1)) for m in (PASSED.search(line), FAILED_N.search(line), IGNORED_N.search(line)) if m)


def read_runs_positional(lines: list[str]) -> tuple[list[Run], set[str]]:
    runs: list[Run] = []
    failed: set[str] = set()
    cur: Run | None = None
    for line in lines:
        m = RUNNING.search(line)
        if m:
            cur = Run(_norm(m.group(2)))
            runs.append(cur)
            continue
        if SECTION_END.search(line):
            cur = None
            continue
        f = RERUN.search(line)
        if f:
            failed.add(f.group(1))
        if cur is None:
            continue
        if cur.count is None and NO_TESTS.search(line):
            cur.count, cur.ok = 0, True
            continue
        c = COUNT.search(line)
        if c and cur.count is None:
            cur.count = int(c.group(1))
        r = RESULT.search(line)
        if r:
            if cur.count is None:
                cur.count = result_count(line)  # no `running N tests` line (a runner such as wasmtime)
            cur.ok = r.group(1) == "ok"
            cur.executed = sum(int(m.group(1)) for m in (PASSED.search(line), FAILED_N.search(line)) if m)
    return runs, failed


def check(targets: list[Target], logs: list[str],
          other_no_harness: frozenset[str] = frozenset()) -> tuple[list[str], list[str]]:
    """(findings, notes): an empty findings list means every target ran; `other_no_harness` are the paths of
    harness = false targets that are not test targets ([`no_harness_paths`]): they are not required to run, but
    their `Running` lines take no block when a log is paired"""
    runs: list[Run] = []
    failed: set[str] = set()
    no_harness = frozenset(p for t in targets if not t.harness for p in t.paths) | other_no_harness
    findings, notes = [], []
    for text in logs:
        r, f, unpairable = read_runs(text, no_harness)
        runs += r
        failed |= f
        findings += unpairable
    known = {p for t in targets for p in t.paths}
    for r in runs:
        if r.marked and r.path not in known:
            findings.append(f"tests-ran: {r.path}: the marker names no test target (cargo metadata lists none there)")
    if not runs and not findings:
        return ["no `Running <file>.rs` line in the logs: nothing was read"], notes
    for t in sorted(targets, key=lambda t: t.name):
        mine = [r for r in runs if r.path in t.paths]
        shown = sorted(t.paths, key=len)[0]
        if not mine:
            findings.append(f"{shown}: never ran (no `Running {shown}` line in any log)")
        elif not t.harness:
            if t.name in failed:
                findings.append(f"{shown}: harness = false target failed")
            else:
                notes.append(f"{shown}: harness = false: ran (Running line, no failure)")
        elif not any(r.count for r in mine):
            findings.append(f"{shown}: ran 0 tests in every run (a feature-gated or empty file: no step "
                            "enables what it needs)")
        elif not any(r.count and r.ok for r in mine):
            findings.append(f"{shown}: no run with tests ended in `test result: ok`")
        elif not any(r.executed and r.ok for r in mine):
            # every run listed its tests and ignored all of them: green only when some run executed them
            # (--ignored / --include-ignored, counted above); tracked debt is a note, anything else a finding
            why = untracked_ignores(t)
            if why is None:
                notes.append(f"{shown}: tracked: every test is #[ignore] with a ledger reason ({LEDGER})")
            else:
                findings.append(f"{shown}: every test was ignored in every run and none ran with --ignored "
                                f"or --include-ignored ({why})")
    return findings, notes


def wiring_key_listed(reason: str, wiring: str) -> bool:
    """`src gap: <key>: <why>` and a `| `<key>` | … |` row in the wiring-debt ledger"""
    rest = reason[len("src gap:"):].strip()
    key = rest.split(":", 1)[0].strip() if ":" in rest else ""
    return bool(key) and re.search(r"^\|\s*`" + re.escape(key) + r"`\s*\|", wiring, re.M) is not None


def untracked_ignores(t: Target) -> str | None:
    """None when every #[ignore] of the target's file carries a tracked reason ("known defect: …" / "src gap: …")
    and is in its ledger: the test listed in docs/oracle-status.md, or for "src gap: <key>: …" the key a row of
    docs/wiring-debt.md; else why not"""
    try:
        src = t.src.read_text(encoding="utf-8") if t.src else None
    except OSError:
        src = None
    if src is None:
        return "its file is not readable"
    try:
        ledger = t.ledger.read_text(encoding="utf-8") if t.ledger else ""
    except OSError:
        ledger = ""
    try:
        wiring = (t.ledger.parent / Path(WIRING_DEBT).name).read_text(encoding="utf-8") if t.ledger else ""
    except OSError:
        wiring = ""
    lines = src.splitlines()
    seen = 0
    for i, line in enumerate(lines):
        m = IGNORE_ATTR.search(line)
        if not m or line.lstrip().startswith("//"):
            continue
        seen += 1
        reason = m.group(1)
        if reason is None or not reason.startswith(TRACKED_REASON):
            return f"an #[ignore] without a tracked reason at line {i + 1}"
        fn = next((f.group(1) for f in (FN.search(x) for x in lines[i + 1:i + 8]) if f), None)
        if fn is not None and f"`{fn}` ({t.src.name})" in ledger:
            continue  # listed in the oracle ledger (known defect or src gap)
        if reason.startswith("src gap:") and wiring_key_listed(reason, wiring):
            continue  # a src gap whose key is a row of the wiring-debt ledger
        return f"`{fn}` is not in {LEDGER}" + (f" and its src gap key is not a row of {WIRING_DEBT}"
                                               if reason.startswith("src gap:") else "")
    if not seen:
        return "no #[ignore] reason found in its file"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--metadata", type=Path, help="cargo metadata JSON to read instead of running cargo")
    ap.add_argument("logs", nargs="+", type=Path)
    a = ap.parse_args(argv)
    if a.metadata:
        meta = json.loads(a.metadata.read_text(encoding="utf-8"))
    else:
        out = subprocess.run(["cargo", "metadata", "--no-deps", "--format-version", "1"], cwd=a.root,
                             capture_output=True, text=True, encoding="utf-8", check=False)
        if out.returncode != 0:
            print(f"tests_ran_check: cargo metadata failed in {a.root}: {out.stderr.strip()}", file=sys.stderr)
            return 1
        meta = json.loads(out.stdout)
    targets = targets_from_metadata(meta)
    if not targets:
        print("tests_ran_check: no test target (cargo metadata lists none): nothing should have run")
        return 0
    logs = []
    for p in a.logs:
        try:
            logs.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError as e:
            print(f"tests_ran_check: cannot read log {p}: {e}", file=sys.stderr)
            return 1
    findings, notes = check(targets, logs, no_harness_paths(meta))
    for n in notes:
        print(f"  {n}")
    for f in findings:
        print(f"tests_ran_check: {f}", file=sys.stderr)
    tracked = sum(1 for n in notes if ": tracked: " in n)
    print(f"tests_ran_check: {len(targets)} test target(s), {len(findings)} not run, {tracked} tracked")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
