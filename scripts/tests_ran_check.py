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
paths (`tests\\x.rs`).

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
PASSED = re.compile(r"\b(\d+) passed\b")
FAILED_N = re.compile(r"\b(\d+) failed\b")
IGNORE_ATTR = re.compile(r"#\[ignore\b(?:\s*=\s*\"([^\"]*)\")?")
FN = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)")
TRACKED_REASON = ("known defect:", "src gap:")
LEDGER = "docs/oracle-status.md"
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


def read_runs(text: str) -> tuple[list[Run], set[str]]:
    runs: list[Run] = []
    failed: set[str] = set()
    cur: Run | None = None
    for raw in text.splitlines():
        line = ANSI.sub("", raw)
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
            cur.ok = r.group(1) == "ok"
            cur.executed = sum(int(m.group(1)) for m in (PASSED.search(line), FAILED_N.search(line)) if m)
    return runs, failed


def check(targets: list[Target], logs: list[str]) -> tuple[list[str], list[str]]:
    """(findings, notes): an empty findings list means every target ran"""
    runs: list[Run] = []
    failed: set[str] = set()
    for text in logs:
        r, f = read_runs(text)
        runs += r
        failed |= f
    findings, notes = [], []
    if not runs:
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


def untracked_ignores(t: Target) -> str | None:
    """None when every #[ignore] of the target's file carries a tracked reason ("known defect: …" / "src gap: …")
    and its test is listed in the oracle ledger; else why not"""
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
        if fn is None or f"`{fn}` ({t.src.name})" not in ledger:
            return f"`{fn}` is not in {LEDGER}"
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
