#!/usr/bin/env python3
"""The audit ignore check (audit_ignore_check.py) over every public repository of the account, at its default branch.

    audit_ignore_live.py [--owner NAME] [--baseline FILE] [--local NAME=DIR] [--write] [--jobs N]

The repositories are the ones the GitHub API lists as public at run time (holder_live.public_repos). Each default
branch is fetched at depth 1 without blobs, and only its .github/workflows/*.yml / *.yaml and scripts/preflight.sh
are read. --local NAME=DIR reads repository NAME (the one a CI run tests) from the checkout DIR instead.

The `cargo audit --ignore` flags are counted per "<repository>/<file>" and compared with the baseline
(conformance/audit-ignore-flags-baseline.toml, written when the check was added): more than the baseline is a finding
(a new flag), fewer is a finding too (stale: lower the row, or drop it at 0, with --write), so the baseline only goes
down. --write rewrites the baseline from what was read (only after the read was whole).

Exit 0 when every repository was read and the counts equal the baseline, 1 on a difference, 2 when a repository
could not be read, no repository was listed, or no file was read across all repositories.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import holder_live as hl  # noqa: E402
import live_stale  # noqa: E402  (the push / daily split of a stale row)
import audit_ignore_check as aic  # noqa: E402

GITHUB = "https://github.com/"
BASELINE = HERE.parent / "conformance" / "audit-ignore-flags-baseline.toml"
HEADER = """# Files of public repositories that pass `--ignore` to `cargo audit` (scripts/audit_ignore_live.py): workflows and
# scripts/preflight.sh. Each row is "<repository>/<file>" = the number of such flags when the check was added; the daily
# run is red on any count above its row (a new one) and on any count below it (stale: lower or drop the row with
# --write). Fix a row by removing the flags; keep an advisory the repository still accepts in .cargo/audit.toml.
"""


def read_repo(base: Path, repo: dict) -> tuple[str, Counter | None, int, str | None]:
    """(name, flags per file or None when the repository is empty, files read, error)"""
    name = repo["name"]
    if repo.get("size", 1) == 0:
        return name, None, 0, None
    g = base / name
    try:
        subprocess.run(["git", "init", "-q", str(g)], check=True, capture_output=True)
        hl.git(g, "remote", "add", "origin", GITHUB + repo["full_name"])
        hl.git(g, "fetch", "-q", "--depth", "1", "--no-tags", "--filter=blob:none", "origin",
               f"+refs/heads/{repo['default_branch']}:refs/remotes/origin/main")
        names = [p for p in hl.git(g, "ls-tree", "-z", "--name-only", "origin/main", ".github/workflows/").split("\0")
                 if p.endswith((".yml", ".yaml"))]
        names += [p for p in hl.git(g, "ls-tree", "-z", "--name-only", "origin/main", "scripts/preflight.sh").split("\0")
                  if p == "scripts/preflight.sh"]
        counts = Counter()
        for p in names:
            short = p.rsplit("/", 1)[-1]
            found = aic.findings(short, hl.git(g, "show", f"origin/main:{p}"))
            if found:
                counts[f"{name}/{short}"] += len(found)
        return name, counts, len(names), None
    except (hl.Unreadable, subprocess.CalledProcessError) as e:
        return name, None, 0, str(e)
    finally:
        shutil.rmtree(g, ignore_errors=True)


def read_local(name: str, d: Path) -> tuple[str, Counter, int, None]:
    files = aic.files_of(d)
    counts = Counter()
    for p in files:
        short = aic.label(d, p)
        found = aic.findings(short, p.read_text(encoding="utf-8", errors="replace"))
        if found:
            counts[f"{name}/{short}"] += len(found)
    return name, counts, len(files), None


def load_baseline(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    return {k: int(v) for k, v in tomllib.loads(path.read_text(encoding="utf-8")).get("flags", {}).items()}


ROW = __import__("re").compile(r"^[A-Za-z0-9._-]+/(?:[A-Za-z0-9._-]+\.ya?ml|preflight\.sh)$")


def lint_baseline(path: Path) -> list[str]:
    """problems of the baseline's form, read without the network: a key not <repository>/<workflow or preflight.sh>,
    a count not above 0 (a fixed row is dropped, not kept at 0); an empty [flags] table is the goal, not a problem"""
    try:
        rows = tomllib.loads(path.read_text(encoding="utf-8")).get("flags", {})
    except (OSError, tomllib.TOMLDecodeError) as e:
        return [f"{path}: unreadable: {e}"]
    out = [f"{path}: {k}: not <repository>/<workflow or preflight.sh>" for k in rows if not ROW.match(k)]
    out += [f"{path}: {k}: count {v} (must be above 0)" for k, v in rows.items() if not isinstance(v, int) or v <= 0]
    return out


def write_baseline(path: Path, counts: Counter) -> None:
    rows = "".join(f'"{k}" = {v}\n' for k, v in sorted(counts.items()) if v > 0)
    path.write_text(HEADER + "[flags]\n" + rows, encoding="utf-8")


def compare_split(counts: Counter, base: dict[str, int]) -> tuple[list[str], list[str], list[str]]:
    """(growth, stale, stale-row lines): a count above its row, a count below it (scripts/live_stale.py)"""
    out, stale, rows = [], [], []
    for k in sorted(set(counts) | set(base)):
        have, want = counts.get(k, 0), base.get(k, 0)
        if have > want:
            out.append(f"found: {k}: {have} `cargo audit --ignore` flag(s) (baseline {want}; keep accepted advisories in .cargo/audit.toml)")
        elif have < want:
            stale.append(f"stale: {k}: {have} now, baseline {want} (lower the row with --write)")
            rows.append(live_stale.stale_row("audit-ignore", "conformance/audit-ignore-flags-baseline.toml", k, have, want))
    return out, stale, rows


def compare(counts: Counter, base: dict[str, int]) -> list[str]:
    growth, stale, _ = compare_split(counts, base)
    return growth + stale


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--owner", default="ext-sakamoro")
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    ap.add_argument("--local", help="NAME=DIR: read repository NAME from the checkout DIR")
    ap.add_argument("--write", action="store_true", help="rewrite the baseline from this read")
    ap.add_argument("--jobs", type=int, default=8)
    live_stale.add_argument(ap)
    ap.add_argument("--lint-baseline", action="store_true", help="only check the baseline's form (no network)")
    a = ap.parse_args(argv)
    if a.lint_baseline:
        problems = lint_baseline(a.baseline)
        for x in problems:
            print(f"baseline: {x}")
        print(f"audit ignore baseline: {len(load_baseline(a.baseline)) if not problems else 0} rows, {len(problems)} problem(s)")
        return 1 if problems else 0
    try:
        repos = hl.public_repos(a.owner)
    except hl.Unreadable as e:
        print(f"audit ignore live: {e}")
        return 2
    if not repos:
        print("audit ignore live: no public repository listed (compared nothing)")
        return 2
    local_name, local_dir = (a.local.split("=", 1) if a.local else (None, None))
    if local_name is not None and local_name not in {r["name"] for r in repos}:
        print(f"audit ignore live: --local {local_name} is not a listed public repository")
        return 2
    with tempfile.TemporaryDirectory() as base:
        todo = [r for r in repos if r["name"] != local_name]
        with ThreadPoolExecutor(a.jobs) as ex:
            results = list(ex.map(lambda r: read_repo(Path(base), r), todo))
    if local_name is not None:
        results.append(read_local(local_name, Path(local_dir)))
    errors = [(n, e) for n, _, _, e in results if e]
    empty = sum(1 for _, c, _, e in results if c is None and e is None)
    compared = sum(n for _, _, n, _ in results)
    counts = Counter()
    for _, c, _, _ in results:
        if c:
            counts.update(c)
    for n, e in errors:
        print(f"unread: {n}: {e[:200]}")
    print(f"audit ignore live: {len(repos)} public repositories, {len(results) - len(errors) - empty} read, {empty} empty, "
          f"{len(errors)} unread, {compared} files read, {sum(counts.values())} `cargo audit --ignore` flag(s) "
          f"in {len(counts)} file(s)")
    if errors or compared == 0:
        return 2
    if a.write:
        write_baseline(a.baseline, counts)
        print(f"audit ignore live: wrote {a.baseline} ({len(counts)} rows)")
        return 0
    growth, stale, rows = compare_split(counts, load_baseline(a.baseline))
    return live_stale.report(growth, stale, rows, a.growth_only)


if __name__ == "__main__":
    sys.exit(main())
