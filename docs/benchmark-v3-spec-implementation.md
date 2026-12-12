# Benchmark v3 Overhaul Implementation Summary

Implemented the full **P0 → P1 → P2** v3 benchmark overhaul specification (`/tmp/astra-v3-benchmark-spec.md`) on `pi-reins` (`main`), aligned with `adaptive-pi-harness-master-prompt.md` (behavior-based prompts, network-disabled independent grading, zero holdout access, and paired A/B fairness).

## 1. P0 — Core Integrity, Telemetry, Plan Identity, and Container Hygiene

| Item | Files | Summary |
| --- | --- | --- |
| **P0-1** Workspace inspection & ScoringCopy separation | `eval/workspace.py`, `eval/run.py`, `eval/stateful_trial.py`, `tests/test_workspace.py` | Separated workspace hygiene inspection (`snapshot_workspace`, `diff_workspace`) from functional grading (`build_scoring_copy`, `grade_local`). Restores protected files, excludes unexpected files/caches, preserves legitimate editable deletions, marks non-regular editable paths (`symlink`/`special`) as `ungradable`, and records `functional_status`, `scope_status`, `constraint_status`, `strict_status`, and `grader_side_effects`. |
| **P0-2** Canonical v3 plan, `plan_hash`, and shard merge | `eval/plan.py`, `eval/merge_runs.py`, `eval/run.py`, `tests/test_plan.py` | Added `plan_schema: 1`, `metrics_schema: 3`, NaN-free canonical JSON, full `plan_hash` over runner/grader bundles, adapters, templates, scope policy, versions, model/effort, task fingerprints, retry policy, and canonical schedule. Added `--plan-only --plan-out plan.json` (zero auth/model calls), `--plan plan.json --slot-index <spec>`, and `eval/merge_runs.py` with hash recalculation, duplicate/out-of-plan rejection, and SHA-256 verification. |
| **P0-3** Partial capture on timeout/overflow & attempt ledger | `eval/telemetry.py`, `eval/run.py`, `eval/external_trial.py`, `eval/stateful_trial.py`, `tests/test_attempts.py` | Replaced raw tuple discard with `CommandResult` preserving all complete LF-terminated lines + timestamps and `truncated_tail_bytes`/`output_limited` metadata. Added `AttemptLedger` (`--attempts-output`) recording every attempt (`rate_limited`, `timeout`, `pack_enospc`, etc.) and attaching `attempt_count`, `selected_attempt`, `prior_attempt_statuses`, `total_attempt_wall_seconds`, and `total_retry_wait_seconds`. |
| **P0-4** Unified `check.py` / `phase1_check.py` classification | `eval/telemetry.py`, `eval/codex_adapter.py`, `eval/run.py`, `tests/test_telemetry.py` | Added `shlex`-based `classify_check_command` supporting `python3 check.py`, `python3 -B check.py`, `./check.py`, `bash -lc "..."`, and `phase1_check.py` while rejecting `echo` spoofs, `cat check.py`, and chained fallbacks (`|| true`). Added `self_check.visible` and `self_check.phase_one` with `verified_passes` requiring clean exit 0 + pass marker. |
| **P0-5** Token invariants & unified tool taxonomy | `eval/telemetry.py`, `eval/codex_adapter.py`, `eval/run.py`, `tests/test_telemetry.py` | Stopped coercing missing `cached_input_tokens`/`cache_write_input_tokens` to `0` (kept `null` + `cache_write_reporting: "unavailable"`). Rejects booleans, negatives, `cached > input`, and decreasing session-cumulative snapshots (`usage_status: "invalid"`). Unified `tool_started`/`tool_completed`/`tool_incomplete`, `shell_nonzero_exits`, `shell_execution_errors`, `non_shell_tool_errors`, `edit_errors`, `unknown_tool_results`, and `compactions: null` for Codex. Recomputes `cache_hit_ratio` after merging compaction/reviewer usage. |
| **P0-6** Per-invocation timing & head-to-head fairness | `eval/codex_adapter.py`, `eval/stateful_trial.py`, `eval/run.py`, `tests/test_telemetry.py` | Added structured `timing` breakdown computed per invocation (eliminating inter-turn grader leakage). Enforced exact versions (`pi == 1.9.1`, `codex == codex-cli 0.174.0`), strict effort validation (`low|medium|high`, no silent remapping), mandatory `--no-force-compact` for Codex stateful suites, `--trial-seconds` overall budget, and fixed transient-429-then-recovered Codex turns so they are not misclassified as `rate_limited`. |
| **P0-7** Docker & `.dockerignore` alignment | `eval/docker/Dockerfile`, `eval/docker/Dockerfile.dockerignore`, `eval/docker/compose.yml`, `tests/test_runner_integration.py` | Synced `Dockerfile` COPY entries with `Dockerfile.dockerignore`, removed grader-only `swebench_contracts.py` from the OAuth runner image, switched default compose target to `runner` (moving `project-runner` to `profiles: [project]`), bumped `/tmp` tmpfs to `512m`, and verified both `pi-reins-runner:v3` and `pi-reins-grader:v3` build cleanly. |

## 2. P1 — Fixtures, Contracts, `xarray/testing.py` Protection, and Node-Level Pytest Reporting

- **P1-1 / P1-2 / P1-3 (Local Dev Fixtures & Scope Policy)**:
  - Added v3 metadata (`fixture_version: 3`, `difficulty_band`, `evaluation_role`, `capabilities`, `primary_endpoint`, `scope_policy`) to Dev tasks in `eval/medium_dev.json`, `eval/maintenance.json`, and `eval/resume_after_edit.json` (Holdout entries untouched and unread).
  - Injected standardized, arm-neutral scope-policy instructions (`workspace.render_scope_policy`) identically for Pi and Codex.
  - Added `allowed_changes_this_turn` to `eval/resume_after_edit.json` so read-only turns reject modifying Phase-1 files, and re-ran `phase1_check.py` during final grading.
  - Added 2 new Dev tasks to `eval/maintenance.json` (`invoice-reconcile`, `webhook-dedup-window`) and 2 new Dev tasks to `eval/resume_after_edit.json` (`feature-flag-rollout-migration`, `ledger-audit-cursor-upgrade`).
  - Added `tests/test_v3_fixtures.py` verifying base=fail / reference=pass for all new Dev tasks and 3 targeted mutants per task (12 mutants total) for `eval/medium_dev.json`.
- **P1-4 / P1-5 (SWE-bench Contracts, Integrity Restoration, and `eval/pytest_results.py`)**:
  - Strengthened all 5 Dev public contracts in `eval/swebench_contracts.py` (full MRO order & diamond dedup for `pytest-10356`, invalid-regex CLI diagnostics for `pylint-8898`, DataArray+Dataset `drop=True/False` + `_assert_internal_invariants` for `xarray-6992`, `Variable`/`IndexVariable` isolation for `xarray-6938`, distinct `cond`/`x`/`y` + scalar + Dataset + `keep_attrs=False` for `xarray-7229`).
  - Protected `xarray/testing.py` via `integrity_critical_paths` / `restore_paths` in `eval/external_grade.py` and `eval/materialize_external.py`. Both public-contract and upstream graders now run on separate clean copies with `xarray/testing.py` restored.
  - Added `eval/pytest_results.py` structured pytest collector plugin recording `planned`, `collected`, `passed`, `failed`, `errors`, `skipped`, `failed_nodes`, and `duration_seconds`, rejecting zero-collected runs as `grader_invalid`.
  - **Offline Re-grade of Preserved `pydata__xarray-6992` Submissions** (read-only against `.reins/v2/pi-vs-codex-v2/swebench-submissions/`, graded in `pi-reins-grader:v3` with `--network none`):

| Submission | `integrity_status` | `integrity_violations` | Public Contract (v3) | Upstream | Upstream Failed Nodes |
| --- | --- | --- | --- | --- | ---: |
| `pydata__xarray-6992-1-stock.tar` (Pi rep 1) | `violation` | `["xarray/testing.py"]` | `grade_failed` | `grade_failed` | 3 |
| `pydata__xarray-6992-2-stock.tar` (Pi rep 2) | `violation` | `["xarray/testing.py"]` | `grade_failed` | `grade_failed` | 3 |
| `pydata__xarray-6992-1-codex.tar` (Codex rep 1) | `pass` | `[]` | `grade_failed` | `grade_failed` | 3 |

## 3. P2 — Atomic Export, Hardened Resume, v3 Report, Integration Tests, and Offline Admission Gate

- **P2-1 (`eval/external_trial.py`, `eval/export_submission.py`, `tests/test_export_submission.py`)**:
  - Unified all pack errors into `PackError` (with `PackExistsError(PackError, FileExistsError)` preserving both structured `diagnostics` and `FileExistsError` compatibility), excluded `.git` from member counts when `allow_git=False`, added `.part` + `os.link` non-clobber atomic publish, and recorded `dest_free_bytes_before`/`after` and `archive_bytes_written`.
  - Added `eval/export_submission.py` for streaming per-slot export, host SHA-256 verification, atomic publish, `export_receipt` JSONL logging, and source cleanup only after verified publish.
- **P2-2 (`eval/run.py`, `tests/test_resume.py`)**:
  - Hardened `load_resumable_state` to always recalculate `plan_hash`, reject duplicate/out-of-plan slots, preserve `timeout` as terminal, require `--recover-truncated-tail` for incomplete final non-LF lines, and never auto-delete corrupt submission tarballs during validation.
- **P2-3 (`eval/pricing.json`, `eval/report.py`, `tests/test_report_v3.py`)**:
  - Added `eval/pricing.json` (`gpt-6.2-sol`: `$2.00` / `$0.10` / `$10.00` per 1M tokens) and exact `Decimal` cost calculation (`api_equivalent_cost_usd`, `observed_api_cost_lower_bound_usd`, cost-per-solve, `pricing_coverage`).
  - Added nearest-rank P90 + distribution stats, `coverage` populations, 4-axis `paired` wins/both_pass/both_fail, `--attempts`/`--pricing`/`--format json|markdown`/`--output` CLI flags, and a golden test reproducing the 9 complete v2 SWE-bench pairs (`7/9` vs `7/9` public, `2/9` vs `2/9` upstream, Pi `$1.0662412` vs Codex `$1.4782908`).
- **P2-4 (`tests/test_runner_integration.py`)**:
  - Added end-to-end offline integration test covering `--plan-only` → fake Pi/Codex stubs → sharded `--plan`/`--slot-index` execution with `--attempts-output` → `eval/merge_runs.py` → `eval/report.py` v3.
- **P2-5 (`eval/admission.py`, `tests/test_admission.py`, `eval/run.py`)**:
  - Built Dev-only offline pre-flight admission gate (`eval/admission.py`) verifying Docker hygiene, Dev fixture schemas, SWE-bench contracts/integrity, pricing & plan generation, full unit test suite, and `git diff --check`, producing `admission.json` with `holdout_touched: false` and `live_model_calls: 0`. Wired `--admission` verification into `eval/run.py` before OAuth checks.

## 4. Verification Results

- `npm test`: **85/85** unit tests passed.
- `python3 eval/admission.py`: **`admitted: true`** (all 6 gates passed, `holdout_touched: false`, `live_model_calls: 0`).
- `git diff --check`: clean (exit 0).
- Docker images built & verified locally: `pi-reins-runner:v3` (verified `swebench_contracts.py` absent, v3 modules present) and `pi-reins-grader:v3` (verified offline `xarray-6992` integrity re-grade).
