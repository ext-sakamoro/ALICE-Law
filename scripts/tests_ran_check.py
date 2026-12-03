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
    python3 scripts/tests_ran_check.py [--root DIR] [--metadata FILE] --evidence --commit SHA tests-ran/*.json

With --evidence the files are what tests_ran_evidence.py wrote for each wrapped test step (one 2>&1 pipe, read as the
command ran): the same rule over their targets, and each file also fails on its own when it was made on another commit
than SHA (the tree judged: no stale or foreign artifact counts) or carries none, when its command exited non-zero,
its --list cross-check or its unpaired list is not empty, or it holds no target (a step that ran no test binary).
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
    runs, failed = read_runs_positional(lines)
    return runs, failed, []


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


def check(targets: list[Target], logs: list[str]) -> tuple[list[str], list[str]]:
    """(findings, notes): an empty findings list means every target ran"""
    runs: list[Run] = []
    failed: set[str] = set()
    no_harness = frozenset(p for t in targets if not t.harness for p in t.paths)
    findings: list[str] = []
    for text in logs:
        r, f, unpairable = read_runs(text, no_harness)
        runs += r
        failed |= f
        findings += unpairable
    if not runs and not findings:
        return ["no `Running <file>.rs` line in the logs: nothing was read"], []
    return verdict(targets, runs, failed, findings)


EVIDENCE_KEYS = ("step", "exit", "targets", "failed", "unpaired", "crosscheck")
FULL_SHA = re.compile(r"[0-9a-f]{40}")


def check_evidence(targets: list[Target], evidence: list[tuple[str, object]],
                   commit: str) -> tuple[list[str], list[str]]:
    """(findings, notes) from the evidence files tests_ran_evidence.py writes ({step, commit, run, exit, targets,
    failed, unpaired, crosscheck}), each as (its name, its parsed JSON), instead of logs: the runs are the files'
    targets. A file is a finding of its own when it is not such an object, when its commit is not `commit` (the tree
    being judged: a stale or another repository's artifact proves nothing about it; a file with no commit too), when
    its command exited non-zero, when its cross-check or its unpaired list is not empty, or when it holds no target: a
    step that ran no test binary is not run (the wrapper writes `targets: []` and exit 0 for a command that printed no
    `Running` line). A file that fails on its commit gives no run. No file at all is a finding."""
    if not evidence:
        return ["no evidence file given: nothing was read"], []
    want = commit.strip().lower()
    if not FULL_SHA.fullmatch(want):
        return [f"the commit to judge is not a full sha: {commit!r}"], []
    runs: list[Run] = []
    failed: set[str] = set()
    findings: list[str] = []
    for name, ev in evidence:
        if not isinstance(ev, dict) or any(k not in ev for k in EVIDENCE_KEYS) or not isinstance(ev["targets"], list):
            findings.append(f"{name}: not an evidence file (keys {', '.join(EVIDENCE_KEYS)})")
            continue
        got = str(ev.get("commit") or "").strip().lower()
        if got != want:
            findings.append(f"{name}: step {ev['step']} was made on commit {got or '(none)'}, not {want} "
                            f"(run {ev.get('run') or '(none)'}): a stale or foreign artifact")
            continue
        if ev["exit"] != 0:
            findings.append(f"{name}: step {ev['step']} exited {ev['exit']}")
        for c in ev["crosscheck"] or []:
            findings.append(f"{name}: step {ev['step']}: cross-check: {c}")
        for u in ev["unpaired"] or []:
            findings.append(f"{name}: step {ev['step']}: unpaired: {u}")
        if not ev["targets"]:
            findings.append(f"{name}: step {ev['step']} holds no test target (its command ran no test binary)")
        for t in ev["targets"]:
            runs.append(Run(_norm(str(t.get("path", ""))), t.get("count"), bool(t.get("ok")), int(t.get("executed") or 0)))
        failed |= set(ev["failed"] or [])
    return verdict(targets, runs, failed, findings)


def verdict(targets: list[Target], runs: list[Run], failed: set[str],
            findings: list[str]) -> tuple[list[str], list[str]]:
    """every target against the runs read (from logs or evidence), adding to the findings already made"""
    findings, notes = list(findings), []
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
    ap.add_argument("--evidence", action="store_true",
                    help="the files are tests_ran_evidence.py's JSON (tests-ran/<step>.json), not logs")
    ap.add_argument("--commit", help="with --evidence: the full sha of the tree judged; every file must carry it")
    ap.add_argument("logs", nargs="+", type=Path)
    a = ap.parse_args(argv)
    if a.evidence and not a.commit:
        print("tests_ran_check: --evidence needs --commit <the full sha judged>", file=sys.stderr)
        return 2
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
            print(f"tests_ran_check: cannot read {'evidence' if a.evidence else 'log'} {p}: {e}", file=sys.stderr)
            return 1
    if a.evidence:
        evidence: list[tuple[str, object]] = []
        for p, text in zip(a.logs, logs):
            try:
                evidence.append((p.name, json.loads(text)))
            except json.JSONDecodeError as e:
                evidence.append((p.name, f"not JSON: {e}"))
        findings, notes = check_evidence(targets, evidence, a.commit)
    else:
        findings, notes = check(targets, logs)
    for n in notes:
        print(f"  {n}")
    for f in findings:
        print(f"tests_ran_check: {f}", file=sys.stderr)
    tracked = sum(1 for n in notes if ": tracked: " in n)
    print(f"tests_ran_check: {len(targets)} test target(s), {len(findings)} not run, {tracked} tracked")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
