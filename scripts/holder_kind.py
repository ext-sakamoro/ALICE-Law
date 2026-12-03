#!/usr/bin/env python3
"""Which kind of holder of ALICE-Law's shared files a repository is, and whether its pin says the same as this table.

A holder's .github/shared-files-pin makes it reachable by a fixture bump (scripts/g11_fixture_bump.py writes the pin
and its shared copies). Most holders are G11 holders: they carry alice-law-conformance.toml and run the G11
self-check at the pinned revision. A holder that only carries shared copies declares it in its pin with one line

    g11 none

and is listed in conformance/copies-only.toml. The two must agree: a pin cannot make a repository copies-only (and so
skip the G11 self-check) without a reviewed change to the table here, and a listed repository whose pin does not
declare it is refused too. A copies-only holder with an alice-law-conformance.toml is refused: a G11 holder cannot
hide behind the declaration.

    holder_kind.py --repo DIR --name ALICE-X      the repository's committed pin and tree against this checkout's table
    holder_kind.py --live                         every holder's main (the rows' repositories and the listed ones)

--live judges each holder at the revision its pin names (the table a fixture bump wrote the pin against), so the
two landings of a new copies-only holder (this table's entry, then the holder's pin) are green in that order:
  1. the pin agrees with the table at its rev: 'g11 none' exactly when that table lists the holder
  2. a copies-only pin with a manifest is refused
  3. a 'g11 none' pin whose rev is not an ancestor of this checkout's HEAD is refused (a pin cannot name a branch
     commit that lists it)
  4. listed at the pin's rev but no longer listed here: refused (an old pin does not hide a removal)
  5. listed here but not at the pin's rev (or no pin yet): pending, shown with the entry's age; refused once the
     entry is older than PENDING_DAYS, so a holder that never gets its pin does not stay green

A private repository's main cannot be read without credentials, so --live cannot judge it. Its entry says
`private = true` and --live only counts it; the holder enforces the declaration itself (--repo, run in its own
receipt): its pin says `visibility private`, and its scripts/preflight.sh runs scripts/shared_files.sh, which compares
its copies with the table (shared_files_check --private, 0 compared fails). A pin that says `visibility private` with
an entry that does not, or the reverse, is refused.

Exit 0 when every repository read agrees, 1 on a finding, 2 when an input cannot be read or nothing was compared.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

LAW = Path(__file__).resolve().parent.parent
TABLE = "conformance/copies-only.toml"
SHARED = "conformance/shared-files.toml"
PIN = ".github/shared-files-pin"
MANIFEST = "alice-law-conformance.toml"
G11 = "g11"
COPIES_ONLY = "copies-only"
PENDING_DAYS = 7
SHARED_CHECK = "scripts/shared_files.sh"
PREFLIGHT = "scripts/preflight.sh"


def declared_kind(pin_text: str) -> str:
    """'copies-only' when the pin has exactly one `g11 none` line, 'g11' when it has no `g11` line; ValueError for any
    other `g11` line (another value, or the line twice)"""
    values = [ln.split()[1] for ln in pin_text.splitlines() if len(ln.split()) == 2 and ln.split()[0] == "g11"]
    stray = [ln for ln in pin_text.splitlines() if ln.split()[:1] == ["g11"] and len(ln.split()) != 2]
    if stray:
        raise ValueError(f"{PIN}: a 'g11' line is 'g11 none' (got {stray[0]!r})")
    if not values:
        return G11
    if values != ["none"]:
        raise ValueError(f"{PIN}: 'g11' is one line 'g11 none' (got {', '.join('g11 ' + v for v in values)})")
    return COPIES_ONLY


def listed(law: Path = LAW) -> dict[str, str]:
    """name -> reason of every copies-only holder in the table; ValueError when an entry is malformed or repeated; an
    ALICE-Law without the table (a revision before it) lists none, so every `g11 none` there is refused"""
    if not (law / TABLE).is_file():
        return {}
    return parse_table((law / TABLE).read_text(encoding="utf-8"))


def parse_table(text: str) -> dict[str, str]:
    return {name: why for name, (why, _) in parse_entries(text).items()}


def parse_private(text: str) -> set[str]:
    """the entries marked `private = true`"""
    return {name for name, (_, private) in parse_entries(text).items() if private}


def listed_private(law: Path = LAW) -> set[str]:
    if not (law / TABLE).is_file():
        return set()
    return parse_private((law / TABLE).read_text(encoding="utf-8"))


def parse_entries(text: str) -> dict[str, tuple[str, bool]]:
    """name -> (why, private) of every entry; ValueError when an entry is malformed or repeated"""
    data = tomllib.loads(text)
    out: dict[str, tuple[str, bool]] = {}
    for e in data.get("holder", []):
        name, why = e.get("name"), e.get("why")
        if not isinstance(name, str) or not name or not isinstance(why, str) or not why.strip():
            raise ValueError(f"{TABLE}: each [[holder]] needs a name and a why (got {e!r})")
        extra = set(e) - {"name", "why", "private"}
        if extra:
            raise ValueError(f"{TABLE}: {name}: unknown key(s) {', '.join(sorted(extra))}")
        private = e.get("private", False)
        if not isinstance(private, bool):
            raise ValueError(f"{TABLE}: {name}: 'private' is true or false (got {private!r})")
        if name in out:
            raise ValueError(f"{TABLE}: {name} is listed twice")
        out[name] = (why, private)
    unknown = set(data) - {"holder"}
    if unknown:
        raise ValueError(f"{TABLE}: unknown key(s) {', '.join(sorted(unknown))}")
    return out


def problems(name: str, pin_text: str | None, has_manifest: bool, table: dict[str, str]) -> list[str]:
    """what disagrees for one repository: its pin's declaration, this table and its manifest"""
    if pin_text is None:
        return [f"{name}: listed in {TABLE} but has no {PIN}"] if name in table else []
    try:
        kind = declared_kind(pin_text)
    except ValueError as e:
        return [f"{name}: {e}"]
    out = []
    if kind == COPIES_ONLY and name not in table:
        out.append(f"{name}: its pin says 'g11 none' but {TABLE} does not list it (a copies-only holder is listed here)")
    if kind == G11 and name in table:
        out.append(f"{name}: listed in {TABLE} but its pin does not say 'g11 none'")
    if kind == COPIES_ONLY and has_manifest:
        out.append(f"{name}: its pin says 'g11 none' but it has {MANIFEST} (a G11 holder cannot declare copies-only)")
    return out


def pin_visibility(pin_text: str) -> str:
    """'private' or 'public' (no line); ValueError for any other value or the line twice"""
    values = [ln.split()[1] for ln in pin_text.splitlines() if len(ln.split()) == 2 and ln.split()[0] == "visibility"]
    if not values:
        return "public"
    if len(values) != 1 or values[0] not in ("public", "private"):
        raise ValueError(f"{PIN}: 'visibility' is one line, 'public' or 'private' (got {', '.join(values)})")
    return values[0]


def private_problems(name: str, pin_text: str, private: set[str], shared_check: bool, preflight: str | None
                     ) -> list[str]:
    """a private copies-only holder enforces its own declaration: its pin and its receipt (the module doc)"""
    try:
        vis = pin_visibility(pin_text)
        kind = declared_kind(pin_text)
    except ValueError as e:
        return [f"{name}: {e}"]
    if kind != COPIES_ONLY:
        return []
    out = []
    if name in private and vis != "private":
        out.append(f"{name}: {TABLE} marks it private but its pin does not say 'visibility private'")
    if name not in private and vis == "private":
        out.append(f"{name}: its pin says 'visibility private' but {TABLE} does not mark it private (--live would "
                   "read a main it cannot see)")
    if name in private:
        if not shared_check:
            out.append(f"{name}: a private copies-only holder carries {SHARED_CHECK} (nothing else compares its copies)")
        if preflight is None or not any(ln.strip().split()[:1] == [SHARED_CHECK] or
                                        ln.strip().startswith(f"bash {SHARED_CHECK}")
                                        for ln in preflight.splitlines()):
            out.append(f"{name}: its {PREFLIGHT} does not run {SHARED_CHECK}, so its receipt compares none of its "
                       "copies")
    return out


def committed(repo: Path, rel: str) -> str | None:
    r = subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{rel}"], capture_output=True)
    return r.stdout.decode("utf-8") if r.returncode == 0 else None


def check_repo(repo: Path, name: str, law: Path = LAW) -> tuple[int, list[str]]:
    table = listed(law)
    pin = committed(repo, PIN)
    if pin is None and name not in table:
        return 2, [f"{name}: no {PIN} committed: not a holder, nothing was compared"]
    found = problems(name, pin, committed(repo, MANIFEST) is not None, table)
    if pin is not None and not found:
        found = private_problems(name, pin, listed_private(law), committed(repo, SHARED_CHECK) is not None,
                                 committed(repo, PREFLIGHT))
    return (1 if found else 0), found


def holders(law: Path = LAW) -> list[str]:
    """every repository a row of the shared-file table lists, and every listed copies-only holder except the private
    ones (their main is not readable here; they enforce their own declaration)"""
    data = tomllib.loads((law / SHARED).read_text(encoding="utf-8"))
    names = {r for f in data.get("file", []) for r in f.get("repos", [])}
    return sorted((names | set(listed(law))) - listed_private(law))


def git(law: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(law), *args], capture_output=True, text=True, encoding="utf-8")


def pin_rev(pin_text: str) -> str | None:
    revs = [ln.split()[1] for ln in pin_text.splitlines() if len(ln.split()) == 2 and ln.split()[0] == "rev"]
    return revs[0] if len(revs) == 1 else None


def listed_at(law: Path, rev: str) -> dict[str, str] | None:
    """the table at rev of this checkout's history ({} before the table existed); None when rev is not a commit here"""
    if git(law, "cat-file", "-e", f"{rev}^{{commit}}").returncode != 0:
        return None
    r = git(law, "show", f"{rev}:{TABLE}")
    return parse_table(r.stdout) if r.returncode == 0 else {}


def on_head(law: Path, rev: str) -> bool:
    return git(law, "merge-base", "--is-ancestor", rev, "HEAD").returncode == 0


def listed_since(law: Path, name: str) -> int:
    """commit time of the oldest commit of HEAD's unbroken run of table revisions that list name"""
    log = git(law, "log", "--format=%H %ct", "HEAD", "--", TABLE)
    if log.returncode != 0:
        raise ValueError(f"git log of {TABLE} failed: {log.stderr.strip()}")
    since = None
    for line in log.stdout.splitlines():
        sha, ct = line.split()
        r = git(law, "show", f"{sha}:{TABLE}")
        if r.returncode != 0 or name not in parse_table(r.stdout):
            break
        since = int(ct)
    if since is None:
        raise ValueError(f"{name} is listed at HEAD but no commit of {TABLE} lists it")
    return since


def judge(law: Path, name: str, pin: str | None, manifest: bool, here: dict[str, str], now: float
          ) -> tuple[list[str], list[str]]:
    """(findings, pending notes) for one holder judged at its pin's rev (rules 1-5 of the module doc)"""
    kind, at = None, {}
    if pin is not None:
        try:
            kind = declared_kind(pin)
        except ValueError as e:
            return [f"{name}: {e}"], []
        rev = pin_rev(pin)
        if rev is None:
            return [f"{name}: its pin has no single 'rev' line"], []
        at = listed_at(law, rev)
        if kind == COPIES_ONLY and not on_head(law, rev):  # an unknown rev is not on HEAD either
            return [f"{name}: its pin says 'g11 none' at {rev[:12]}, which is not on this ALICE-Law's main"], []
        at = at or {}
        found = []
        if kind == COPIES_ONLY and name not in at:
            found.append(f"{name}: its pin says 'g11 none' but {TABLE} at {rev[:12]} does not list it")
        if kind == G11 and name in at:
            found.append(f"{name}: {TABLE} at its pin's rev {rev[:12]} lists it but its pin does not say 'g11 none'")
        if kind == COPIES_ONLY and manifest:
            found.append(f"{name}: its pin says 'g11 none' but it has {MANIFEST} (a G11 holder cannot declare copies-only)")
        if name in at and name not in here:
            found.append(f"{name}: its pin's rev {rev[:12]} lists it copies-only but this ALICE-Law no longer does")
        if found:
            return found, []
    if name in here and name not in at:
        days = (now - listed_since(law, name)) / 86400
        note = f"{name}: pending pin, listed {days:.1f} d ago, its pin does not declare 'g11 none' at a rev that lists it yet"
        if days > PENDING_DAYS:
            return [f"{note} (over {PENDING_DAYS} d: bump its pin)"], []
        return [], [note]
    return [], []


def check_live(law: Path = LAW, read=None, now: float | None = None) -> tuple[int, list[str], int, list[str]]:
    """(verdict, findings, repositories compared, pending notes): each holder's main judged at its pin's rev;
    `read(name, rel)` gives a file's text at main or None (default: a blob-less clone per repository, sfc.Remote)"""
    here = listed(law)
    now = time.time() if now is None else now
    if read is None:
        sys.path.insert(0, str(law / "scripts"))
        import shared_files_check as sfc  # noqa: E402 (this checkout's checker)
        tmp = tempfile.mkdtemp(prefix="holder-kind-")
        remote = sfc.Remote(Path(tmp))

        def read(name: str, rel: str) -> str | None:
            data = sfc.show(remote(name), "origin/main", rel)
            return data.decode("utf-8") if data is not None else None
    found, pending, compared, unread = [], [], 0, []
    for name in holders(law):
        try:
            pin = read(name, PIN)
            manifest = read(name, MANIFEST) is not None
        except Exception as e:  # noqa: BLE001 (a repository that cannot be read is named, never skipped)
            unread.append(f"{name}: main could not be read ({e})")
            continue
        if pin is None and name not in here:
            continue  # holds shared copies without a pin: not this check's (the copies check reads it)
        compared += 1
        f, p = judge(law, name, pin, manifest, here, now)
        found += f
        pending += p
    if unread:
        return 2, found + unread, compared, pending
    if compared == 0:
        return 2, ["no holder with a pin was read: nothing was compared"], 0, pending
    return (1 if found else 0), found, compared, pending


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--repo", type=Path)
    mode.add_argument("--live", action="store_true")
    ap.add_argument("--name")
    a = ap.parse_args(argv)
    try:
        if a.live:
            verdict, found, n, pending = check_live()
            for f in found:
                print(f"holder_kind: {f}", file=sys.stderr)
            for p in pending:
                print(f"holder_kind: {p}")
            print(f"holder_kind: {n} holder(s) compared, {len(listed())} copies-only listed "
                  f"({len(listed_private())} private, not read here: each enforces its own pin and receipt), "
                  f"{len(pending)} pending pin, {len(found)} finding(s)")
            return verdict
        if not a.name:
            ap.error("--repo needs --name")
        verdict, found = check_repo(a.repo.resolve(), a.name)
    except (ValueError, OSError, tomllib.TOMLDecodeError) as e:
        print(f"holder_kind: {e}: nothing was compared", file=sys.stderr)
        return 2
    for f in found:
        print(f"holder_kind: {f}", file=sys.stderr)
    if verdict == 0:
        print(f"holder_kind: {a.name}: "
              + (("private copies-only, listed, no manifest, its receipt runs " + SHARED_CHECK)
                 if a.name in listed_private() else
                 "copies-only, listed, no manifest" if a.name in listed() else "G11 holder (not listed copies-only)"))
    return verdict


if __name__ == "__main__":
    sys.exit(main())
