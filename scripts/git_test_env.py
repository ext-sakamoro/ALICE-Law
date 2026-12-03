"""The git environment a holder's shared test files run with: no host or system git configuration, and a fixed identity.

A shared test creates throwaway repositories and commits, checks out, fetches and pushes in them. Without this, each of
those git runs reads the configuration of the machine the receipt runs on, and a core.hooksPath there runs every hook
on every fixture operation (measured: 1.6 s against 0.06 s for one commit and checkout). A CI runner has no
hooksPath, so the cost showed only on developer machines, and a machine's signing, credential or url-rewrite settings
changed what a fixture did there and nowhere else.

`isolated(env)` returns a copy of env with:
  GIT_CONFIG_GLOBAL = os.devnull, GIT_CONFIG_NOSYSTEM = 1   no machine or system configuration file is read
  GIT_AUTHOR_* / GIT_COMMITTER_* = TEST_IDENTITY             a fixture commit does not depend on the machine's user.name
Configuration passed in the environment (GIT_CONFIG_COUNT / _KEY_n / _VALUE_n) is kept: g11_self_check sends ALICE-Law's
url to the pinned checkout that way. A test that needs a setting on purpose passes it with `git -c` or its own
GIT_CONFIG_GLOBAL file.

Used by g11_self_check.run_shared_tests, for the clones it makes and for every shared test file it runs.
"""
from __future__ import annotations

import os

TEST_IDENTITY = {
    "GIT_AUTHOR_NAME": "suite",
    "GIT_AUTHOR_EMAIL": "suite@invalid",
    "GIT_COMMITTER_NAME": "suite",
    "GIT_COMMITTER_EMAIL": "suite@invalid",
}


def isolated(env: dict) -> dict:
    """env with no machine or system git configuration and the test identity (the module doc)"""
    out = dict(env)
    out["GIT_CONFIG_GLOBAL"] = os.devnull
    out["GIT_CONFIG_NOSYSTEM"] = "1"
    out.update(TEST_IDENTITY)
    return out
