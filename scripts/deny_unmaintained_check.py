#!/usr/bin/env python3
"""cargo-deny configurations whose advisory checks depend on the cargo-deny version, or that let a stale ignore pass.

    deny_unmaintained_check.py --repo DIR      every tracked deny.toml of a checkout (git ls-files)

Two keys of `[advisories]`, each a finding of its own when a deny.toml does not set it:

- `unmaintained = "all"`: cargo-deny 0.22 changed the default to the workspace's own crates, so an unmaintained
  advisory on a transitive crate is no longer reported there, while an older cargo-deny still reports it. Without the
  key the same deny.toml gives two answers on two machines.
- `unused-ignored-advisory = "deny"`: an ignore of an advisory that is not encountered (the crate left the
  Cargo.lock, or no locked version is affected) is then an error in cargo-deny's own run, so a stale ignore cannot
  stay and hide the next advisory of that id. The verdict is cargo-deny's, with its matcher and its database, in the
  repository's own CI; this check only reads the configuration.

A deny.toml with no `[advisories]` table is a finding for both keys, and one that does not parse as TOML is a finding.

Prints one line per finding ("found: <path>#<key>: ...") and a summary. Exit 0 when none, 1 on any, 2 when no
deny.toml was read (an empty read compares nothing).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

# (row suffix, key in [advisories], the value it must have)
KEYS = (("unmaintained", "unmaintained", "all"), ("unused-ignored", "unused-ignored-advisory", "deny"))


def is_deny_toml(path: str) -> bool:
    return path == "deny.toml" or path.endswith("/deny.toml")


def findings(path: str, text: str) -> list[tuple[str, str]]:
    """(row suffix, finding) of one deny.toml: one per [advisories] key it does not set to its value"""
    try:
        cfg = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return [("parse", f"{path}: does not parse as TOML ({e})")]
    adv = cfg.get("advisories")
    adv = adv if isinstance(adv, dict) else {}
    out = []
    for suffix, key, want in KEYS:
        have = adv.get(key)
        if have != want:
            shown = "absent" if have is None else repr(have)
            out.append((suffix, f'{path}: [advisories] {key} is {shown} (set {key} = "{want}")'))
    return out


def check_repo(repo: Path) -> tuple[list[str], int]:
    """(findings, deny.toml files read) of a checkout: the tracked files, so an untracked scratch file is not read"""
    r = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        return [f"{repo}: not a git checkout ({r.stderr.strip()[:120]})"], 0
    paths = sorted(p for p in r.stdout.split("\0") if p and is_deny_toml(p))
    found = []
    for p in paths:
        found += [f"{p}#{s}: {f.split(': ', 1)[1]}"
                  for s, f in findings(p, (repo / p).read_text(encoding="utf-8", errors="replace"))]
    return found, len(paths)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, type=Path)
    a = ap.parse_args(argv)
    found, n = check_repo(a.repo)
    for f in found:
        print(f"found: {f}")
    print(f"deny advisories config: {n} deny.toml read, {len(found)} finding(s)")
    if n == 0:
        return 2
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
