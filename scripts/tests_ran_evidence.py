#!/usr/bin/env python3
"""Run a test command and write what ran as evidence a checker reads instead of the log.

    python3 scripts/tests_ran_evidence.py --step <name> [--out tests-ran] -- <test command ...>

The command runs with its stdout and stderr in one pipe, so cargo's `Running <file>.rs` lines and the test
binaries' `running N tests` / `test result:` lines arrive in the order they were written (a CI log keeps the two
streams apart and loses that order). The output is passed through unchanged and read on the way with
tests_ran_check.py's reader (Running / Doc-tests sections, `running N` blocks nested on a stack, a lone `test
result:` under a runner such as wasmtime). Whatever a later step prints, the evidence is what this command ran.

Written to <out>/<step>.json:
    {"step", "commit", "run", "command", "exit", "targets": [{"path", "binary", "count", "executed", "ignored", "filtered", "ok",
     "listed"}], "failed": [...], "unpaired": [...], "crosscheck": [...]}

`commit` is the commit the step ran on (GITHUB_SHA, else `git rev-parse HEAD` in the directory it runs in, else null)
and `run` the CI run (GITHUB_RUN_ID, null outside CI): the reader judges a tree only with files made on its commit.

Cross-check (a second source that is not the run's output): for each native test binary the run named (every
Running line's binary that is not .wasm, read relative to the directory the wrapper runs in), `<binary> --list
--format terse` gives the tests it holds; the run's passed + failed + ignored + filtered out must equal that count,
else the step fails (a binary that ran fewer tests than it has, without saying they were filtered). A native binary
that is not a file there, or a Running line that names none, fails the step too: nothing compared is never a pass
(run the wrapper from the directory cargo prints its paths against). A .wasm binary is run by a runner such as
wasmtime and is not listed.

Exit code: the command's own, unchanged, when it is not 0. When the command exits 0 and the cross-check finds a
mismatch, 1. An evidence file that cannot be written is exit 2 (no evidence is a failure, never a pass).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("tests_ran_check", HERE / "tests_ran_check.py")
trc = importlib.util.module_from_spec(_spec)
sys.modules["tests_ran_check"] = trc
_spec.loader.exec_module(trc)

BINARY = re.compile(r"\bRunning (?:unittests )?\S+\.rs \(([^)]+)\)")
IGNORED_N = re.compile(r"\b(\d+) ignored\b")
FILTERED_N = re.compile(r"\b(\d+) filtered out\b")
TERSE = re.compile(r": (test|bench)$")


def run(command: list[str], sink=sys.stdout) -> tuple[int, str]:
    """(exit code, the merged output); the output is also written to `sink` line by line"""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")
    lines = []
    assert proc.stdout is not None
    for line in proc.stdout:
        sink.write(line)
        sink.flush()
        lines.append(line)
    return proc.wait(), "".join(lines)


def binaries(text: str) -> dict[str, str]:
    """source path (as cargo prints it) -> the binary of its Running line, in order of appearance"""
    out = {}
    for raw in text.splitlines():
        m = BINARY.search(trc.ANSI.sub("", raw))
        r = trc.RUNNING.search(trc.ANSI.sub("", raw))
        if m and r:
            out.setdefault(trc._norm(r.group(2)), m.group(1).strip())
    return out


def result_tallies(text: str) -> dict[str, dict]:
    """source path -> ignored / filtered of its first `test result:` line read in order (one pipe: positional)"""
    tallies: dict[str, dict] = {}
    cur = None
    depth = 0
    for raw in text.splitlines():
        line = trc.ANSI.sub("", raw)
        r = trc.RUNNING.search(line)
        if r:
            cur, depth = trc._norm(r.group(2)), 0
            continue
        if trc.SECTION_END.search(line):
            cur, depth = None, 0
            continue
        if cur is None:
            continue
        if trc.COUNT.search(line):
            depth += 1
            continue
        if trc.RESULT.search(line):
            depth -= 1
            if depth <= 0 and cur not in tallies:  # the outermost block's own result (a child's is nested)
                tallies[cur] = {"ignored": int((IGNORED_N.search(line) or [0, 0])[1]),
                                "filtered": int((FILTERED_N.search(line) or [0, 0])[1])}
    return tallies


def listed(binary: Path) -> int | None:
    """the number of tests `<binary> --list --format terse` names; None when it cannot be listed"""
    try:
        out = subprocess.run([str(binary), "--list", "--format", "terse"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return sum(1 for ln in out.stdout.splitlines() if TERSE.search(ln.strip()))


def provenance(cwd: Path) -> tuple[str | None, str | None]:
    """(the commit the step ran on, the CI run id): GITHUB_SHA / GITHUB_RUN_ID, else git's HEAD and no run"""
    sha = os.environ.get("GITHUB_SHA") or None
    if sha is None:
        try:
            out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True,
                                 encoding="utf-8", check=False)
            sha = out.stdout.strip() or None if out.returncode == 0 else None
        except OSError:
            sha = None
    return sha, os.environ.get("GITHUB_RUN_ID") or None


def evidence(step: str, command: list[str], code: int, text: str, cwd: Path) -> dict:
    runs, failed, unpaired = trc.read_runs(text)
    bins = binaries(text)
    tallies = result_tallies(text)
    targets, crosscheck = [], []
    for r in runs:
        t = tallies.get(r.path, {"ignored": 0, "filtered": 0})
        b = bins.get(r.path)
        row = {"path": r.path, "binary": b, "count": r.count, "executed": r.executed, "ignored": t["ignored"],
               "filtered": t["filtered"], "ok": r.ok, "listed": None}
        bp = (cwd / b) if b else None
        if bp is None:
            crosscheck.append(f"{r.path}: its Running line names no binary (nothing to list)")
        elif bp.suffix == ".wasm":
            pass  # run by a runner (wasmtime), not a native binary to list; its count comes from the run
        elif not bp.is_file():
            crosscheck.append(f"{r.path}: binary not found: {b} (from {cwd}; nothing was listed)")
        else:
            n = listed(bp)
            row["listed"] = n
            if n is None:
                crosscheck.append(f"{r.path}: {b} --list --format terse failed")
            elif r.count is not None and r.executed + t["ignored"] + t["filtered"] != n:
                crosscheck.append(f"{r.path}: ran {r.executed} + ignored {t['ignored']} + filtered {t['filtered']}"
                                  f" != {n} listed by {b} --list")
        targets.append(row)
    commit, run_id = provenance(cwd)
    return {"step": step, "commit": commit, "run": run_id, "command": command, "exit": code, "targets": targets, "failed": sorted(failed),
            "unpaired": unpaired, "crosscheck": crosscheck}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--" not in argv:
        print("usage: tests_ran_evidence.py --step <name> [--out DIR] -- <test command ...>", file=sys.stderr)
        return 2
    i = argv.index("--")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--step", required=True)
    ap.add_argument("--out", type=Path, default=Path("tests-ran"))
    a = ap.parse_args(argv[:i])
    command = argv[i + 1:]
    if not command:
        print("tests_ran_evidence: no command after --", file=sys.stderr)
        return 2
    code, text = run(command)
    ev = evidence(a.step, command, code, text, Path.cwd())
    try:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / f"{re.sub(r'[^A-Za-z0-9._-]+', '_', a.step)}.json").write_text(json.dumps(ev, indent=1),
                                                                                encoding="utf-8")
    except OSError as e:
        print(f"tests_ran_evidence: cannot write the evidence: {e}", file=sys.stderr)
        return 2
    for c in ev["crosscheck"]:
        print(f"tests_ran_evidence: {c}", file=sys.stderr)
    if code != 0:
        return code
    return 1 if ev["crosscheck"] else 0


if __name__ == "__main__":
    sys.exit(main())
