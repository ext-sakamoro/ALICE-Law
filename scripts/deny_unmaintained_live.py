#!/usr/bin/env python3
"""The deny unmaintained check (deny_unmaintained_check.py) over every public repository of the account, at its default branch.

    deny_unmaintained_live.py [--owner NAME] [--baseline FILE] [--local NAME=DIR] [--write] [--jobs N]

The repositories are the ones the GitHub API lists as public at run time (holder_live.public_repos). Each default
branch is fetched at depth 1 without blobs, and only its tracked deny.toml files (at any depth) are read. --local
NAME=DIR reads repository NAME (the one a CI run tests) from the checkout DIR instead.

Each [advisories] key a deny.toml does not set (deny_unmaintained_check.KEYS: unmaintained = "all",
unused-ignored-advisory = "deny") is a row "<repository>/<path>#<key>" of the baseline
(conformance/deny-unmaintained-baseline.toml, written when the check was added). A finding not in the baseline is red
(a new one). A baseline row whose file now sets the key is resolved: the repository fixed it at its own landing,
which is the migration path, so it is printed as a `prune:` line and does not fail for GRACE_DAYS after the last
commit that changed that deny.toml on the default branch (read from history fetched GRACE_WINDOW_DAYS back); a
resolved row still in the baseline after that, or whose last change is older than the fetched history, is red
(`stale:`). So the baseline only goes down, and someone prunes it (--write) within a week. --write rewrites the
baseline from what was read (only after the read was whole).

Exit 0 when every repository was read and there is no new finding and no stale row (prune lines allowed), 1 otherwise,
2 when a repository could not be read, no repository was listed, or no deny.toml was read across all repositories.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deny_unmaintained_check as duc  # noqa: E402
import holder_live as hl  # noqa: E402

GITHUB = "https://github.com/"
GRACE_DAYS = 7
GRACE_WINDOW_DAYS = 40
BASELINE = HERE.parent / "conformance" / "deny-unmaintained-baseline.toml"
HEADER = """# deny.toml files of public repositories that do not set an [advisories] key (scripts/deny_unmaintained_live.py).
# "#unmaintained": unmaintained = "all" (cargo-deny 0.22 checks unmaintained advisories only for the workspace's own
# crates by default, older versions check the whole tree). "#unused-ignored": unused-ignored-advisory = "deny" (a stale
# ignore is then cargo-deny's own error). Each row is "<repository>/<path>#<key>" = 1, written when the check was
# added; the daily run is red on a finding without a row (a new one); a row whose file now sets the key is a prune
# line for 7 days after that file's last change and red after that (drop it with --write). Fix a row at the repository's
# next landing: add the key, and with unused-ignored-advisory remove the ignores cargo-deny then reports as not
# encountered.
"""


def last_change(g: Path, path: str) -> float | None:
    """the commit time of the last commit on origin/main that changed `path`, None when it is older than the fetched
    history (a shallow boundary commit holds every file, so a hit on it says nothing about when the file changed)"""
    out = hl.git(g, "log", "-1", "--format=%H %ct", "origin/main", "--", path).strip()
    if not out:
        return None
    sha, ct = out.split()
    shallow = g / ".git" / "shallow"
    if shallow.exists() and sha in shallow.read_text(encoding="utf-8").split():
        return None
    return float(ct)


def read_repo(base: Path, repo: dict) -> tuple[str, set[str] | None, int, str | None, dict[str, float | None]]:
    """(name, finding rows or None when the repository is empty, deny.toml files read, error,
    <repository>/<path> -> last change time of each deny.toml)"""
    name = repo["name"]
    if repo.get("size", 1) == 0:
        return name, None, 0, None, {}
    g = base / name
    try:
        subprocess.run(["git", "init", "-q", str(g)], check=True, capture_output=True)
        hl.git(g, "remote", "add", "origin", GITHUB + repo["full_name"])
        hl.git(g, "fetch", "-q", "--depth", "1", "--no-tags", "--filter=blob:none", "origin",
               f"+refs/heads/{repo['default_branch']}:refs/remotes/origin/main")
        paths = [p for p in hl.git(g, "ls-tree", "-r", "-z", "--name-only", "origin/main").split("\0")
                 if p and duc.is_deny_toml(p)]
        rows = set()
        for p in paths:
            rows |= {f"{name}/{p}#{s}" for s, _ in duc.findings(p, hl.git(g, "show", f"origin/main:{p}"))}
        changed: dict[str, float | None] = {}
        if paths:
            since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - GRACE_WINDOW_DAYS * 86400))
            hl.git(g, "fetch", "-q", f"--shallow-since={since}", "--no-tags", "--filter=blob:none", "origin",
                   f"+refs/heads/{repo['default_branch']}:refs/remotes/origin/main")
            changed = {f"{name}/{p}": last_change(g, p) for p in paths}
        return name, rows, len(paths), None, changed
    except (hl.Unreadable, subprocess.CalledProcessError) as e:
        return name, None, 0, str(e), {}
    finally:
        shutil.rmtree(g, ignore_errors=True)


def read_local(name: str, d: Path) -> tuple[str, set[str] | None, int, str | None, dict[str, float | None]]:
    r = subprocess.run(["git", "-C", str(d), "ls-files", "-z"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        return name, None, 0, f"{d}: not a git checkout", {}
    paths = sorted(p for p in r.stdout.split("\0") if p and duc.is_deny_toml(p))
    rows = {f"{name}/{p}#{s}" for p in paths
            for s, _ in duc.findings(p, (d / p).read_text(encoding="utf-8", errors="replace"))}
    changed = {}
    for p in paths:
        t = subprocess.run(["git", "-C", str(d), "log", "-1", "--format=%ct", "--", p],
                           capture_output=True, text=True, encoding="utf-8").stdout.strip()
        changed[f"{name}/{p}"] = float(t) if t else None
    return name, rows, len(paths), None, changed


def load_baseline(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return set(tomllib.loads(path.read_text(encoding="utf-8")).get("files", {}))


ROW = re.compile(r"^[A-Za-z0-9._-]+/(?:[A-Za-z0-9._-]+/)*deny\.toml#(?:unmaintained|unused-ignored|parse)$")


def lint_baseline(path: Path) -> list[str]:
    """problems of the baseline's form, read without the network: no [files] rows, a key not
    <repository>/<path to a deny.toml>#<key>, a value other than 1 (a fixed row is dropped, not kept)"""
    try:
        rows = tomllib.loads(path.read_text(encoding="utf-8")).get("files", {})
    except (OSError, tomllib.TOMLDecodeError) as e:
        return [f"{path}: unreadable: {e}"]
    if not rows:
        return [f"{path}: no [files] row (an empty baseline compares nothing)"]
    out = [f"{path}: {k}: not <repository>/<path>/deny.toml#<key>" for k in rows if not ROW.match(k)]
    out += [f"{path}: {k}: value {v!r} (must be 1)" for k, v in rows.items() if v != 1 or isinstance(v, bool)]
    return out


def write_baseline(path: Path, rows: set[str]) -> None:
    path.write_text(HEADER + "[files]\n" + "".join(f'"{k}" = 1\n' for k in sorted(rows)), encoding="utf-8")


def compare(rows: set[str], base: set[str], changed: dict[str, float | None] | None = None,
            now: float | None = None) -> tuple[list[str], list[str]]:
    """(red lines, prune lines): a finding not in the baseline is red; a resolved baseline row is a prune line while
    its deny.toml changed at most GRACE_DAYS ago, and red when it changed longer ago or when that is not known"""
    changed = changed or {}
    now = time.time() if now is None else now
    red = [f"found: {k}: the [advisories] key is not set (not in the baseline)" for k in sorted(rows - base)]
    prune = []
    for k in sorted(base - rows):
        t = changed.get(k.split("#", 1)[0])
        age = None if t is None else (now - t) / 86400
        if age is not None and age <= GRACE_DAYS:
            prune.append(f"prune: {k}: sets the key now, its deny.toml changed {age:.1f} day(s) ago "
                         f"(drop the row with --write within {GRACE_DAYS} days)")
        else:
            shown = f"{age:.1f} day(s) ago" if age is not None else f"more than {GRACE_WINDOW_DAYS} days ago or unknown"
            red.append(f"stale: {k}: sets the key now and is still in the baseline, its deny.toml changed {shown} "
                       f"(drop the row with --write)")
    return red, prune


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--owner", default="ext-sakamoro")
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    ap.add_argument("--local", help="NAME=DIR: read repository NAME from the checkout DIR")
    ap.add_argument("--write", action="store_true", help="rewrite the baseline from this read")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--lint-baseline", action="store_true", help="only check the baseline's form (no network)")
    a = ap.parse_args(argv)
    if a.lint_baseline:
        problems = lint_baseline(a.baseline)
        for x in problems:
            print(f"baseline: {x}")
        print(f"deny unmaintained baseline: {len(load_baseline(a.baseline)) if not problems else 0} rows, "
              f"{len(problems)} problem(s)")
        return 1 if problems else 0
    try:
        repos = hl.public_repos(a.owner)
    except hl.Unreadable as e:
        print(f"deny unmaintained live: {e}")
        return 2
    if not repos:
        print("deny unmaintained live: no public repository listed (compared nothing)")
        return 2
    local_name, local_dir = (a.local.split("=", 1) if a.local else (None, None))
    if local_name is not None and local_name not in {r["name"] for r in repos}:
        print(f"deny unmaintained live: --local {local_name} is not a listed public repository")
        return 2
    with tempfile.TemporaryDirectory() as base:
        todo = [r for r in repos if r["name"] != local_name]
        with ThreadPoolExecutor(a.jobs) as ex:
            results = list(ex.map(lambda r: read_repo(Path(base), r), todo))
    if local_name is not None:
        results.append(read_local(local_name, Path(local_dir)))
    errors = [(n, e) for n, _, _, e, _ in results if e]
    empty = sum(1 for _, r, _, e, _ in results if r is None and e is None)
    read = sum(n for _, _, n, _, _ in results)
    rows, changed = set(), {}
    for _, r, _, _, c in results:
        if r:
            rows |= r
        changed.update(c)
    for n, e in errors:
        print(f"unread: {n}: {e[:200]}")
    print(f"deny unmaintained live: {len(repos)} public repositories, {len(results) - len(errors) - empty} read, "
          f"{empty} empty, {len(errors)} unread, {read} deny.toml read, {len(rows)} key(s) not set")
    if errors or read == 0:
        return 2
    if a.write:
        write_baseline(a.baseline, rows)
        print(f"deny unmaintained live: wrote {a.baseline} ({len(rows)} rows)")
        return 0
    red, prune = compare(rows, load_baseline(a.baseline), changed)
    for line in prune + red:
        print(line)
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
