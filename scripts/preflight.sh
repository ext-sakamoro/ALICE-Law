#!/usr/bin/env bash
# Local run of the checks CI makes on every push, before pushing:
#   scripts/preflight.sh [--quick]
# (--quick is accepted and runs the same checks; the conformance roster reads the release-train
# repositories through `gh api`, and the strict shared-file check reads every listed main from GitHub,
# about two minutes; the others need no network.)
# The end to end crate and the resolution against crates.io are not run here.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== tests of the scripts"
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 'python 3.11 or later is needed (tomllib)')"
python3 scripts/test_dep_consistency.py
python3 scripts/test_release_train.py
python3 scripts/test_release_train_main.py
python3 scripts/test_semver_gate.py
python3 scripts/test_release_baseline.py
python3 scripts/test_expected_failure.py
python3 scripts/expected_failure.py --check
python3 scripts/test_public_text_check.py
python3 scripts/test_name_key.py
python3 scripts/test_licence_files_check.py
python3 scripts/test_holder_live.py
python3 scripts/test_public_text_live.py
python3 scripts/test_public_text_commits_live.py
python3 scripts/public_text_commits_live.py --check-ack
python3 scripts/test_live_scope_note.py
python3 scripts/live_scope_note.py --event push --summary /dev/null
# the base every comparison with an earlier commit uses (scripts/ci_base.py: the merge-base with origin/main)
base=$(python3 scripts/ci_base.py)
python3 scripts/licence_files_check.py --repo . --holder-base-ref "$base"
python3 scripts/test_readme_roster_check.py
python3 scripts/test_conformance_docs_schema_check.py
python3 scripts/test_conformance_roster_check.py
python3 scripts/test_land_law_state.py
python3 scripts/test_run_tests_shifted_clock.py
python3 scripts/run_tests_shifted_clock.py
python3 scripts/test_workflow_gh_token_check.py
python3 scripts/workflow_gh_token_check.py
python3 scripts/test_g11_table_check.py
python3 scripts/test_tests_ran_check.py
python3 scripts/test_tests_ran_evidence.py
python3 scripts/test_g11_table_gen.py
python3 scripts/test_g11_self_check.py
python3 scripts/test_g11_fixture_bump.py
python3 scripts/test_subprocess_encoding_check.py
python3 scripts/subprocess_encoding_check.py
python3 scripts/test_checker_case.py
# the no-panic ratchet (.github/workflows/no-panic-ci.yml): the scanner's tests, the ratchet's tests, this repository's row
RUSTUP_TOOLCHAIN=1.98.1 cargo test -q --locked --manifest-path tools/no-panic-scan/Cargo.toml
RUSTUP_TOOLCHAIN=1.98.1 python3 scripts/test_no_panic_ratchet.py
RUSTUP_TOOLCHAIN=1.98.1 python3 scripts/no_panic_ratchet.py --only ALICE-Law=.
python3 scripts/test_structural_lint.py
python3 scripts/structural_lint.py --only ALICE-Law=.
python3 scripts/test_g1_coverage_live.py
python3 scripts/test_pass_anchor_ratchet.py
python3 scripts/pass_anchor_ratchet.py --check-baseline
python3 scripts/test_g1_clippy_block.py
python3 scripts/g1_coverage_live.py --only ALICE-Law=.
python3 scripts/test_main_mode.py
python3 scripts/test_gen_law_status.py
python3 scripts/test_readme_parity_check.py
python3 scripts/test_gen_law_readme_block.py
python3 scripts/test_changed_paths.py
python3 scripts/test_workflow_concurrency.py
python3 scripts/workflow_concurrency.py
python3 scripts/test_workflow_tool_pins.py
python3 scripts/workflow_tool_pins.py
python3 scripts/test_workflow_pipefail.py
python3 scripts/workflow_pipefail.py
python3 scripts/test_check_pipe_grep_q.py
python3 scripts/check_pipe_grep_q.py
python3 scripts/test_locked_lockfile_check.py
python3 scripts/locked_lockfile_check.py
python3 scripts/test_measure_conformance.py
python3 scripts/test_fold_set_check.py
python3 scripts/test_added_function_pins.py
python3 scripts/test_surface_claims_check.py
python3 scripts/test_surface_claims_propose.py
python3 scripts/test_shared_files_check.py
python3 scripts/test_gen_shared_files.py
python3 scripts/test_consumer_table_parse.py
python3 scripts/test_holder_kind.py
python3 scripts/test_shared_files_strict.py
python3 scripts/test_holder_mode_check.py
python3 scripts/test_shared_files_branch_live.py
python3 scripts/test_conformance_live_workflow.py
python3 scripts/test_reader_map_core.py
python3 scripts/test_conformance_reader_map.py
python3 scripts/conformance_reader_map.py
python3 scripts/test_crates_conformance_ci.py
python3 scripts/test_live_baseline_delta.py

echo "== the ratchets' base (scripts/ci_base.py: the merge-base with origin/main for a local run)"
python3 scripts/test_ci_base.py
python3 scripts/test_ratchet_base_check.py
python3 scripts/ratchet_base_check.py

echo "== the line-number reference baseline does not rise against the base"
python3 scripts/test_line_refs_ratchet.py
python3 scripts/test_line_refs_propose.py
line_base=$(mktemp)
if git cat-file -e "$base":conformance/line-refs-baseline.toml 2>/dev/null; then
  git show "$base":conformance/line-refs-baseline.toml > "$line_base"
else
  rm -f "$line_base"
fi
python3 scripts/line_refs_ratchet.py --baseline conformance/line-refs-baseline.toml --base "$line_base"
rm -f "$line_base"

echo "== the shared-file table reads, and this repository's copies equal it (the comparison with
# every listed repository's main runs on every push to main and daily, conformance-live.yml)"
if git cat-file -e "$base":conformance/shared-files.toml 2>/dev/null; then
  base_table=$(mktemp)
  git show "$base":conformance/shared-files.toml > "$base_table"
  python3 scripts/shared_files_check.py --table conformance/shared-files.toml --base-table "$base_table" --lock-file .github/workflows/conformance-live.yml
  python3 scripts/consumer_table_parse.py --table conformance/shared-files.toml --base-table "$base_table"
  rm -f "$base_table"
else
  python3 scripts/shared_files_check.py --table conformance/shared-files.toml --no-base-table --lock-file .github/workflows/conformance-live.yml
  python3 scripts/consumer_table_parse.py --table conformance/shared-files.toml
fi
python3 scripts/shared_files_check.py --table conformance/shared-files.toml --repo . --name ALICE-Law

echo "== the shared-file table against every listed main (other bytes, a missing copy, a pending row past its time and
# nothing compared are findings; an unlisted holder of the same bytes is a counted note here: a rollout that lands in
# another repository during this run must not make the run fail. The strict pair, where that holder is a finding
# too, is scripts/shared_files_strict.sh: it runs on the tree to be pushed right before a push to main, and
# conformance-live.yml on every push to main)"
# in the landing mode (base: the table at $base, scripts/ci_base.py): a row that converged on the mains while this
# change is checked, and that the change left as the base has it, is a note (conformance-live.yml on main asks for the
# regeneration)
python3 scripts/shared_files_branch_live.py --base-ref "$base" --lock-file .github/workflows/conformance-live.yml

echo "== a holder's own shared-file check (its scripts/shared_files.sh, the table and checker of this commit)"
python3 scripts/holder_mode_check.py --holder ALICE-Analytics

echo "== README names every release-train repository"
python3 scripts/readme_roster_check.py

echo "== conformance docs and schema agree"
python3 scripts/conformance_docs_schema_check.py

echo "== this repository's own conformance inputs (no other repository read; the members' mains are read on every
# push to main and daily, .github/workflows/conformance-live.yml)"
python3 scripts/conformance_roster_check.py --internal

echo "== the README Status section is the generated one"
python3 scripts/gen_law_status.py --check

echo "== README.md and README_JP.md agree"
python3 scripts/readme_parity_check.py

echo "== public text: the tree"
python3 scripts/name_key_absent.py --require-key
python3 scripts/public_text_check.py --tree HEAD --require-private-names

echo "== public text: the commits since the base"
if [ "$(git rev-list --count "$base..HEAD")" -gt 0 ]; then
  python3 scripts/public_text_check.py --range "$base..HEAD" --require-private-names
else
  echo "no commit outside origin/main"
fi
echo "preflight: ok"
