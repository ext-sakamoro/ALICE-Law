#!/usr/bin/env python3
"""`cargo audit` commands that pass `--ignore` in workflows or scripts/preflight.sh.

    audit_ignore_check.py --repo DIR      the workflows (.github/workflows/*.yml, *.yaml) and scripts/preflight.sh

An advisory a repository accepts is kept in one place per tool: `[advisories] ignore` in deny.toml for cargo deny and
`.cargo/audit.toml` for cargo audit. A `--ignore RUSTSEC-…` flag on a `cargo audit` command line is a second list, in
the workflow and copied into preflight.sh; cargo audit does not fail on an ignore that no longer matches, so the flags
stayed after the advisories went away (2026-12: 23 repositories carried the same template flags, none still needed).
Every `--ignore` / `--ignore=` on a `cargo audit` command is a finding.

The text is read line by line (no YAML or shell parser): a line ending in a backslash continues on the next, so a
command spread over lines is one command; text after `#` is a comment and is not read. A `cargo audit` inside a
heredoc or a quoted string is read like any other line.

Prints one line per finding ("found: <file>:<line>: ...") and a summary. Exit 0 when none, 1 on any, 2 when no file
was read (an empty read compares nothing).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

AUDIT = re.compile(r"\bcargo[ -]audit\b")
IGNORE = re.compile(r"(?<![\w-])--ignore(?:=|\s+)(\S+)")


def commands(text: str) -> list[tuple[int, str]]:
    """(1-based first line, joined text) of each command, comments removed and backslash continuations joined"""
    out: list[tuple[int, str]] = []
    start, parts = None, []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0] if "#" in raw else raw
        cont = line.rstrip().endswith("\\")
        if start is None:
            start = i
        parts.append(line.rstrip()[:-1] if cont else line)
        if not cont:
            out.append((start, " ".join(parts)))
            start, parts = None, []
    if parts:
        out.append((start or 1, " ".join(parts)))
    return out


def flags(text: str) -> list[tuple[int, str]]:
    """(line, advisory id) of each `--ignore` passed to a `cargo audit` command"""
    out = []
    for line, cmd in commands(text):
        if AUDIT.search(cmd):
            out += [(line, m.group(1)) for m in IGNORE.finditer(cmd[AUDIT.search(cmd).end():])]
    return out


def findings(name: str, text: str) -> list[str]:
    return [f"{name}:{ln}: cargo audit --ignore {adv} (keep an accepted advisory in .cargo/audit.toml)"
            for ln, adv in flags(text)]


def files_of(repo: Path) -> list[Path]:
    wf = repo / ".github" / "workflows"
    out = sorted(p for p in wf.glob("*") if p.suffix in (".yml", ".yaml")) if wf.is_dir() else []
    pre = repo / "scripts" / "preflight.sh"
    return out + ([pre] if pre.is_file() else [])


def label(repo: Path, p: Path) -> str:
    return "preflight.sh" if p.name == "preflight.sh" and p.parent.name == "scripts" else p.name


def check_repo(repo: Path) -> tuple[list[str], int]:
    """(findings, files read) of a checkout"""
    files = files_of(repo)
    found = []
    for p in files:
        found += findings(label(repo, p), p.read_text(encoding="utf-8", errors="replace"))
    return found, len(files)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True, type=Path)
    a = ap.parse_args(argv)
    found, n = check_repo(a.repo)
    for f in found:
        print(f"found: {f}")
    print(f"audit ignore: {n} files read, {len(found)} `cargo audit --ignore` flag(s)")
    if n == 0:
        return 2
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
