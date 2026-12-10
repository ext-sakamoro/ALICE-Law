#!/usr/bin/env python3
"""The push / daily split of a baseline that only goes down, shared by the live checks (scripts/*_live.py and the
ratchets conformance-live runs).

A baseline row above what a repository now has is stale: the repository fixed something at its own landing and the
row was not lowered. On the daily run (schedule) a stale row is red. On a push or a dispatched run it is a note:
the run checks a change in flight, and red there would fail every later Law push for another repository's fix
(2026-12-10: SDF main removed its `cargo audit --ignore` flags, and every Law receipt was red until the
audit-ignore baseline was lowered by hand). Growth is red on every run.

Every stale row is also printed as one machine-readable line, on every run:

    stale-row: <check> <baseline file> <row> now=<count> baseline=<count>

so the daily run's red names its follow-up (the repository, the check, the exact row and the value to lower it to):
the reader of the scheduled runs turns these lines into a named follow-up and the run stays red until the row is
lowered.
"""
from __future__ import annotations

import argparse
import re

STALE_ROW = re.compile(r"^stale-row: (\S+) (\S+) (\S+) now=(\d+) baseline=(\d+)$")


def add_argument(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--growth-only", action="store_true",
                    help="a push or dispatched run: only growth fails; a stale row (fixed upstream) is a note, and red "
                         "on the daily run")


def stale_row(check: str, baseline: str, row: str, now: int, want: int) -> str:
    """the machine-readable line of one stale row (STALE_ROW reads it back)"""
    if now >= want:
        raise ValueError(f"{row}: now {now} is not below baseline {want}")
    if any(c.isspace() for c in check + baseline + row):
        raise ValueError(f"stale-row fields carry no whitespace: {check!r} {baseline!r} {row!r}")
    return f"stale-row: {check} {baseline} {row} now={now} baseline={want}"


def report(growth: list[str], stale: list[str], stale_rows: list[str], growth_only: bool) -> int:
    """print the findings and return the exit code: growth is red always; stale is red unless growth_only, where each
    stale line is printed as a note; the stale-row lines are printed on every run"""
    for line in growth:
        print(line)
    for line in stale:
        print(f"note (stale, red on the daily run): {line}" if growth_only else line)
    for line in stale_rows:
        print(line)
    if growth:
        return 1
    return 0 if growth_only or not stale else 1
