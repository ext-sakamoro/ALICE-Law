#!/usr/bin/env python3
"""Tests of scripts/public_text.sh.

`PublicText` needs no network: what it cannot know to compare exits 2 (a malformed
pin, a base that is not a commit), before anything is fetched. `Planted` takes the
checker at this repository's pin and shows it has teeth: a planted note link is a
finding, and the same tree without it is clean with a non-zero file count. It takes the
checker from this repository's pin (its `rev` and `sha256`) but not this repository's
settings: a pin may also approve settings (a third line `config-sha256 <sha256 of
.public-text.toml>`), and settings name this repository's own files (an allowance for a
line of its CHANGELOG is a finding where that line is absent). `SettingsApproval` plants a
pin with that line and settings of its own, so the approval is exercised in every
repository, whether or not it has settings.

`Planted` and `SettingsApproval` read ALICE-Law from a local mirror, with git held to the file
protocol, so a fetch from anywhere else fails at once instead of waiting on a connection. The
mirror is PUBLIC_TEXT_LAW=file://<dir> when it is set (the Public text workflow builds it in one
step, `scripts/public_text.sh mirror <dir>` with the revisions `--law-revs` prints); when it is
not set (a local run, ALICE-Law's self-check of the shared tests, a holder's own preflight), the
tests build that mirror once themselves with the same command, which is the one fetch they make
and is stopped by its deadline; a mirror that cannot be built is one named failure, never a skip.
`FetchDeadline` shows that a fetch which never finishes is stopped with a message, on a local
listener that never answers, for the check, for `mirror` and for the tests' own build.

The check itself (the checker at the pin on the tree and the commits) runs in the
Public text workflow and in scripts/preflight.sh.

usage: python3 scripts/test_public_text.py
       python3 scripts/test_public_text.py --law-revs   (the ALICE-Law revisions the tests read)
"""
from __future__ import annotations

import atexit
import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "public_text.sh"
GOOD_PIN = "rev " + "a" * 40 + "\nsha256 " + "b" * 64 + "\n"


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


class PublicText(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="public-text-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.r = self.tmp / "r"
        (self.r / "scripts").mkdir(parents=True)
        (self.r / ".github").mkdir()
        shutil.copy(SCRIPT, self.r / "scripts" / "public_text.sh")
        git("init", "-q", "-b", "main", cwd=self.r)
        (self.r / ".github" / "public-text-pin").write_text(GOOD_PIN)
        git("add", "-A", cwd=self.r)
        git("commit", "-qm", "c", cwd=self.r)
        # (no network: a fetch would fail with a git error, never exit 2 with these messages)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.env["HOME"] = str(self.tmp)

    def run_script(self, *args: str, base: str | None = None) -> subprocess.CompletedProcess:
        env = dict(self.env)
        if base is not None:
            env["PUBLIC_TEXT_BASE"] = base
        return subprocess.run(["bash", "scripts/public_text.sh", *args], cwd=self.r, capture_output=True, text=True,
                              env=env, timeout=60)

    def test_a_base_that_is_not_a_commit_exits_2(self) -> None:
        for args, base in ((("nosuchref",), None), (("deadbeef" * 5,), None), ((), "nosuchref"),
                           ((), "0" * 40)):
            with self.subTest(args=args, base=base):
                p = self.run_script(*args, base=base)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn("is not a commit in this repository", p.stderr)
                self.assertNotIn("no new commit", p.stdout)

    def test_a_malformed_pin_exits_2(self) -> None:
        for pin in ("", "rev abc\nsha256 " + "b" * 64 + "\n", "rev " + "a" * 40 + "\n", "sha256 " + "b" * 64 + "\n",
                    "rev " + "A" * 40 + "\nsha256 " + "b" * 64 + "\n"):
            with self.subTest(pin=pin):
                (self.r / ".github" / "public-text-pin").write_text(pin)
                p = self.run_script(base="HEAD")
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn("needs 'rev <40 hex>' and 'sha256 <64 hex>'", p.stderr)



# A note link, built at run time so this file itself carries none
LINK = "[" * 2 + "x_y" + "]" * 2

# An earlier ALICE-Law revision whose checker differs from later ones, with that file's
# SHA-256: the script must fetch the revision the pin names, not a branch
EARLIER_PIN = ("rev 779fa443f95bc0caca5ca2d5bdb9156051fd6143\n"
               "sha256 e439fdd7495e45486b67d57d227f828426b703c0224b8a00d2e8a1c2f1e66594\n")
# the first ALICE-Law revision whose checker reads --new-since (what `new` asks of it)
NEW_SINCE_PIN = ("rev a5824065c35f161c07d5a158f21198fb198494ee\n"
                 "sha256 8ee9743011aaae3d684d6ea5b95fd6ae84fd55918f3ccf9881f006469130ef36\n")


def law_revs() -> list[str]:
    """The ALICE-Law revisions the tests read: this repository's pin, then the two named above"""
    pin_rev = (ROOT / ".github" / "public-text-pin").read_text().split()[1]
    revs = [pin_rev]
    for pin in (EARLIER_PIN, NEW_SINCE_PIN):
        r = pin.split()[1]
        if r not in revs:
            revs.append(r)
    return revs


class MirrorUnavailable(Exception):
    """the tests' own mirror of ALICE-Law could not be built (the message says why)"""


def build_mirror(dest: Path, source: str | None = None, seconds: str | None = None) -> None:
    """Build the mirror the tests read at `dest` with `scripts/public_text.sh mirror` and the revisions
    `law_revs` names. `source` is where ALICE-Law is fetched from (default the script's own) and `seconds`
    the deadline (default the script's); raises MirrorUnavailable with the script's message when it fails"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.pop("PUBLIC_TEXT_LAW", None)
    if source is not None:
        env["PUBLIC_TEXT_LAW"] = source
    if seconds is not None:
        env["PUBLIC_TEXT_FETCH_SECONDS"] = seconds
    p = subprocess.run(["bash", str(SCRIPT), "mirror", str(dest), *law_revs()], cwd=ROOT, env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=600)
    if p.returncode != 0:
        raise MirrorUnavailable(f"building the tests' mirror of ALICE-Law at {dest} failed (rc {p.returncode}): "
                                f"{(p.stdout + p.stderr).strip()}")


_OWN_MIRROR: dict[str, str] = {}


def own_mirror() -> str:
    """The file:// url of the mirror these tests built themselves, built on first use (once per process)"""
    if "url" not in _OWN_MIRROR:
        if "error" in _OWN_MIRROR:
            raise MirrorUnavailable(_OWN_MIRROR["error"])
        tmp = tempfile.mkdtemp(prefix="public-text-law-")
        atexit.register(shutil.rmtree, tmp, True)
        try:
            build_mirror(Path(tmp) / "alice-law.git")
        except MirrorUnavailable as e:
            _OWN_MIRROR["error"] = str(e)
            raise
        _OWN_MIRROR["url"] = "file://" + str(Path(tmp) / "alice-law.git")
    return _OWN_MIRROR["url"]


def mirror_env(case: unittest.TestCase) -> dict[str, str]:
    """The environment for a run that reads ALICE-Law: from the local mirror only, with git held to the file
    protocol (a fetch from the network fails at once). The mirror is PUBLIC_TEXT_LAW when it is set (it must be a
    file:// directory), otherwise the one these tests build themselves; a mirror that cannot be had fails the test"""
    law = os.environ.get("PUBLIC_TEXT_LAW", "")
    if law:
        if not law.startswith("file://") or not Path(law[len("file://"):]).is_dir():
            case.fail(f"PUBLIC_TEXT_LAW={law!r} is not a file:// mirror: build one with "
                      f"`scripts/public_text.sh mirror <dir> $(python3 scripts/test_public_text.py --law-revs)` "
                      f"and set PUBLIC_TEXT_LAW=file://<dir>, or leave it unset and the tests build it")
    else:
        try:
            law = own_mirror()
        except MirrorUnavailable as e:
            case.fail(str(e))
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["PUBLIC_TEXT_LAW"] = law
    env["GIT_ALLOW_PROTOCOL"] = "file"
    return env


def plant_repo(source: Path, r: Path, settings: bool) -> None:
    """A repository at `r` with the script and the pin of `source`. With `settings`, the pin as it
    is and `source`'s `.public-text.toml` (which the pin's config-sha256 line approves); without,
    only the pin's checker (`rev` and `sha256`) and no settings."""
    (r / "scripts").mkdir(parents=True)
    (r / ".github").mkdir()
    shutil.copy(SCRIPT, r / "scripts" / "public_text.sh")
    pin = (source / ".github" / "public-text-pin").read_text()
    if settings:
        shutil.copy(source / ".public-text.toml", r / ".public-text.toml")
    else:
        pin = "".join(l for l in pin.splitlines(keepends=True) if l.split()[:1] in (["rev"], ["sha256"]))
    (r / ".github" / "public-text-pin").write_text(pin)
    (r / "README.md").write_text("A clean file.\n")
    git("init", "-q", "-b", "main", cwd=r)


class Planted(unittest.TestCase):
    """The checker at this repository's pin, on a repository with and without a planted
    note link, in the tree and in a commit message, and the integrity of what is fetched
    (reads ALICE-Law from the local mirror)."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="public-text-planted-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.r = self.tmp / "r"
        plant_repo(ROOT, self.r, settings=False)
        self.env = mirror_env(self)

    def commit(self, message: str = "c") -> None:
        git("add", "-A", cwd=self.r)
        git("commit", "-qm", message, cwd=self.r)

    def run_script(self, base: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "scripts/public_text.sh", base], cwd=self.r, capture_output=True,
                              text=True, env=self.env, timeout=60)

    def check(self) -> subprocess.CompletedProcess:
        self.commit()
        return self.run_script("HEAD")

    def test_a_planted_note_link_is_a_finding(self) -> None:
        (self.r / "notes.md").write_text(f"see {LINK} for the reason\n")
        p = self.check()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("notes.md:1:", p.stdout)

    def test_the_same_tree_without_it_is_clean(self) -> None:
        p = self.check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"public text: 0 findings in [1-9][0-9]* files at HEAD")

    def test_a_note_link_in_a_commit_message_is_a_finding(self) -> None:
        self.commit("base")
        (self.r / "README.md").write_text("A clean file, changed.\n")
        self.commit(f"see {LINK} for the reason")
        head = git("rev-parse", "HEAD", cwd=self.r)
        p = self.run_script("HEAD~1")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn(f"commit {head[:12]} message:1:", p.stdout)
        self.assertIn("1 findings in 1 commits", p.stdout)

    def test_a_clean_commit_range_is_clean(self) -> None:
        self.commit("base")
        (self.r / "README.md").write_text("A clean file, changed.\n")
        self.commit("a clean message")
        p = self.run_script("HEAD~1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("public text: 0 findings in 1 commits", p.stdout)

    def test_no_new_commit_reads_no_range(self) -> None:
        p = self.check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("no new commit (base HEAD is HEAD)", p.stdout)
        self.assertNotIn("commits", p.stdout)

    def test_a_wrong_checksum_exits_2(self) -> None:
        rev = (ROOT / ".github" / "public-text-pin").read_text().split()[1]
        (self.r / ".github" / "public-text-pin").write_text(f"rev {rev}\nsha256 {'0' * 64}\n")
        p = self.check()
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertRegex(p.stderr, r"public_text_check\.py at [0-9a-f]{40} has sha256 [0-9a-f]{64}, "
                                   r"\.github/public-text-pin says 0{64}")
        self.assertNotIn("findings", p.stdout)

    def run_new(self, pin: str) -> subprocess.CompletedProcess:
        """`new` on a branch with one commit of its own beyond a fetched remote ref, at `pin`"""
        (self.r / ".github" / "public-text-pin").write_text(pin)
        self.commit("base")
        git("update-ref", "refs/remotes/origin/main", "HEAD", cwd=self.r)
        (self.r / "f.txt").write_text("f\n")
        self.commit("feature")
        env = dict(self.env, PUBLIC_TEXT_BRANCH="feature")
        return subprocess.run(["bash", "scripts/public_text.sh", "new"], cwd=self.r, capture_output=True, text=True,
                              env=env, timeout=60)

    def test_new_with_a_pin_before_new_since_names_the_pin_move(self) -> None:
        # the pinned checker has no --new-since: not an argparse error, but the revision the pin must move to
        p = self.run_new(EARLIER_PIN)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("has no --new-since", p.stderr)
        self.assertIn("move .github/public-text-pin to ALICE-Law a5824065c35f161c07d5a158f21198fb198494ee", p.stderr)
        self.assertNotIn("usage:", p.stderr)

    def test_new_with_a_pin_that_has_new_since_reads_its_commit(self) -> None:
        p = self.run_new(NEW_SINCE_PIN)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"in 1 commits")

    def test_the_named_revision_is_fetched(self) -> None:
        (self.r / ".github" / "public-text-pin").write_text(EARLIER_PIN)
        p = self.check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"public text: 0 findings in [1-9][0-9]* files at HEAD")


class SettingsApproval(unittest.TestCase):
    """A pin with a third line `config-sha256 <sha256>` approves the settings file
    `.public-text.toml` with that hash. A source shaped that way (this repository's checker
    revision and SHA-256, settings of the test's own) is planted, so the copy of the settings and
    the checker's comparison are both exercised in every repository (reads ALICE-Law from the local mirror)."""

    SETTINGS = "[public-text]\n"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="public-text-settings-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.source = self.tmp / "source"
        (self.source / ".github").mkdir(parents=True)
        rev, checker = (ROOT / ".github" / "public-text-pin").read_text().split()[1:4:2]
        approved = hashlib.sha256(self.SETTINGS.encode()).hexdigest()
        (self.source / ".github" / "public-text-pin").write_text(
            f"rev {rev}\nsha256 {checker}\nconfig-sha256 {approved}\n")
        (self.source / ".public-text.toml").write_text(self.SETTINGS)
        self.r = self.tmp / "r"
        self.env = mirror_env(self)

    def check(self) -> subprocess.CompletedProcess:
        git("add", "-A", cwd=self.r)
        git("commit", "-qm", "c", cwd=self.r)
        return subprocess.run(["bash", "scripts/public_text.sh", "HEAD"], cwd=self.r, capture_output=True,
                              text=True, env=self.env, timeout=60)

    def test_a_pin_that_approves_the_copied_settings_is_clean(self) -> None:
        plant_repo(self.source, self.r, settings=True)
        self.assertTrue((self.r / ".public-text.toml").is_file(), "the settings were not copied")
        p = self.check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"public text: 0 findings in [1-9][0-9]* files at HEAD")

    def test_settings_the_pin_does_not_approve_are_a_finding(self) -> None:
        plant_repo(self.source, self.r, settings=True)
        (self.r / ".public-text.toml").write_text(self.SETTINGS + "\n")
        p = self.check()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("config-sha256 does not match .public-text.toml", p.stdout)

    def test_the_planted_form_keeps_the_checker_and_drops_the_approval(self) -> None:
        # what Planted plants from a repository whose pin approves settings: the checker only
        plant_repo(self.source, self.r, settings=False)
        pin = (self.r / ".github" / "public-text-pin").read_text().splitlines()
        self.assertEqual([l.split()[0] for l in pin], ["rev", "sha256"])
        self.assertFalse((self.r / ".public-text.toml").exists())
        p = self.check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stdout, r"public text: 0 findings in [1-9][0-9]* files at HEAD")

    def test_a_pin_that_approves_settings_that_are_absent_is_a_finding(self) -> None:
        plant_repo(self.source, self.r, settings=True)
        (self.r / ".public-text.toml").unlink()
        p = self.check()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("config-sha256 does not match .public-text.toml", p.stdout)


class NewSince(unittest.TestCase):
    """`new`: the commits a push with no previous head newly publishes (HEAD less every other fetched remote
    branch), read without network through `--plan`: a branch from main with one commit of its own reads that
    one commit and not main's history; a repository's first push (no other branch on the remote) reads every
    commit, the root included; a remote with other branches none of which was fetched exits 2; the pushed
    branch's own remote ref is not one of the others"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="public-text-new-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "GITHUB_REF_NAME"}
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.env["HOME"] = str(self.tmp)
        self.remote = self.tmp / "remote.git"
        git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.tmp)
        self.r = self.tmp / "r"
        git("init", "-q", "-b", "main", str(self.r), cwd=self.tmp)
        (self.r / "scripts").mkdir()
        (self.r / ".github").mkdir()
        shutil.copy(SCRIPT, self.r / "scripts" / "public_text.sh")
        (self.r / ".github" / "public-text-pin").write_text(GOOD_PIN)
        git("remote", "add", "origin", str(self.remote), cwd=self.r)
        for i in range(3):
            (self.r / f"m{i}.txt").write_text(f"{i}\n")
            git("add", "-A", cwd=self.r)
            git("commit", "-qm", f"main {i}", cwd=self.r)

    def plan(self, branch: str) -> subprocess.CompletedProcess:
        env = dict(self.env, PUBLIC_TEXT_BRANCH=branch)
        return subprocess.run(["bash", "scripts/public_text.sh", "new", "--plan"], cwd=self.r, capture_output=True,
                              text=True, env=env, timeout=60)

    def test_a_branch_from_main_reads_only_its_own_commit(self) -> None:
        git("push", "-q", "origin", "main", cwd=self.r)
        git("fetch", "-q", "origin", cwd=self.r)
        git("checkout", "-qb", "feature", cwd=self.r)
        (self.r / "f.txt").write_text("f\n")
        git("add", "-A", cwd=self.r)
        git("commit", "-qm", "feature 1", cwd=self.r)
        # pushed: the branch's own remote ref is HEAD, and is not one of the others
        git("push", "-q", "origin", "feature", cwd=self.r)
        git("fetch", "-q", "origin", cwd=self.r)
        p = self.plan("feature")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("plan: new since 1 ref(s), 1 commit(s)", p.stdout)
        self.assertIn("plan: not refs/remotes/origin/main", p.stdout)
        self.assertNotIn("refs/remotes/origin/feature", p.stdout)

    def test_the_first_push_of_a_repository_reads_every_commit_root_included(self) -> None:
        git("push", "-q", "origin", "main", cwd=self.r)
        git("fetch", "-q", "origin", cwd=self.r)
        p = self.plan("main")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("plan: new since 0 ref(s), 3 commit(s)", p.stdout)

    def test_other_branches_not_fetched_exit_2(self) -> None:
        git("push", "-q", "origin", "main", cwd=self.r)
        git("checkout", "-qb", "feature", cwd=self.r)
        git("push", "-q", "origin", "feature", cwd=self.r)
        # nothing fetched: the remote has main, the clone has no remote ref of it
        for ref in git("for-each-ref", "--format=%(refname)", "refs/remotes", cwd=self.r).split():
            git("update-ref", "-d", ref, cwd=self.r)
        p = self.plan("feature")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("none was fetched", p.stderr)


class FetchDeadline(unittest.TestCase):
    """A fetch of ALICE-Law that never finishes (a local listener that accepts and never answers) is stopped after
    PUBLIC_TEXT_FETCH_SECONDS with a message and exit 2, for the check, for `mirror` and for the tests' own build of
    the mirror; and with git held to the file protocol, the network URL fails at once (what keeps `Planted` off the
    network)"""

    SECONDS = 2

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="public-text-deadline-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.r = self.tmp / "r"
        (self.r / "scripts").mkdir(parents=True)
        (self.r / ".github").mkdir()
        shutil.copy(SCRIPT, self.r / "scripts" / "public_text.sh")
        git("init", "-q", "-b", "main", cwd=self.r)
        (self.r / ".github" / "public-text-pin").write_text(GOOD_PIN)
        git("add", "-A", cwd=self.r)
        git("commit", "-qm", "c", cwd=self.r)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(self.listener.close)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.held: list[socket.socket] = []
        self.addCleanup(lambda: [c.close() for c in self.held])
        threading.Thread(target=self.accept_and_hold, daemon=True).start()
        port = self.listener.getsockname()[1]
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", HOME=str(self.tmp), GIT_ALLOW_PROTOCOL="file:http",
                        PUBLIC_TEXT_LAW=f"http://127.0.0.1:{port}/ALICE-Law",
                        PUBLIC_TEXT_FETCH_SECONDS=str(self.SECONDS))

    def accept_and_hold(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.held.append(conn)

    def run_timed(self, *args: str, env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, float]:
        t = time.monotonic()
        p = subprocess.run(["bash", "scripts/public_text.sh", *args], cwd=self.r, capture_output=True, text=True,
                           env=env or self.env, timeout=30)
        return p, time.monotonic() - t

    def test_a_fetch_that_never_answers_is_stopped_with_a_message(self) -> None:
        p, took = self.run_timed("HEAD")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(f"did not finish in {self.SECONDS} s (PUBLIC_TEXT_FETCH_SECONDS): stopped", p.stderr)
        self.assertGreaterEqual(took, self.SECONDS)
        self.assertLess(took, self.SECONDS + 15)
        self.assertGreater(len(self.held), 0, "the fetch never reached the listener: nothing was measured")

    def test_mirror_stops_the_same_way(self) -> None:
        p, _ = self.run_timed("mirror", str(self.tmp / "law.git"), "a" * 40)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(f"did not finish in {self.SECONDS} s", p.stderr)
        self.assertGreater(len(self.held), 0, "the fetch never reached the listener: nothing was measured")

    def test_the_tests_own_mirror_build_stops_the_same_way(self) -> None:
        t = time.monotonic()
        with self.assertRaises(MirrorUnavailable) as e:
            build_mirror(self.tmp / "own.git", source=self.env["PUBLIC_TEXT_LAW"], seconds=str(self.SECONDS))
        self.assertIn(f"did not finish in {self.SECONDS} s (PUBLIC_TEXT_FETCH_SECONDS): stopped", str(e.exception))
        self.assertLess(time.monotonic() - t, self.SECONDS + 15)
        self.assertGreater(len(self.held), 0, "the fetch never reached the listener: nothing was measured")

    def test_a_network_url_fails_at_once_when_git_is_held_to_files(self) -> None:
        env = dict(self.env, GIT_ALLOW_PROTOCOL="file", PUBLIC_TEXT_FETCH_SECONDS="20",
                   PUBLIC_TEXT_LAW="https://github.com/ext-sakamoro/ALICE-Law")
        p, took = self.run_timed("HEAD", env=env)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("did not finish", p.stderr)
        self.assertLess(took, 10)

    def test_a_deadline_that_is_not_a_number_exits_2(self) -> None:
        for value in ("0", "-1", "x", "1.5"):
            with self.subTest(value=value):
                p, _ = self.run_timed("HEAD", env=dict(self.env, PUBLIC_TEXT_FETCH_SECONDS=value))
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn("needs a whole number of seconds above 0", p.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["--law-revs"]:
        print(" ".join(law_revs()))
        sys.exit(0)
    unittest.main()
