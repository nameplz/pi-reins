# Benchmark v2: external task admission

This is a historical admission record. The current admission command rejects SWE-bench and Terminal-Bench plans pending Docker-backed reference verification. [Current evaluation protocol](evaluation.md#current-v3-grading-and-admission)

The public manifests contain **five dev and two holdout tasks for Track 1** and **two dev and two holdout tasks for Track 2** with initial workspace SHA-256 pins. All eleven were checked offline: each starter failed the intended graded behavior, and each reference passed the same grading protocol. These are **adapted subsets**, not official SWE-bench or Terminal-Bench leaderboard runs. Raw archives, original dataset rows, verifiers, and reference fixes are local, ignored artifacts under `.reins/v2/`; they are not shipped with Pi or staged in the OAuth runner. Holdout was exercised only for offline admission, not by an agent.

## Track 1 — SWE-bench Verified

Verified [revision `78f471bf…`](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/78f471bf655a3137b2e8a75af1501690ec009ec3), Parquet SHA-256 `030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25`, checked against downloaded bytes. The original four rows are labeled `1-4 hours`; the Round 2 dev expansion adds one `>4 hours` multi-file refactor bug (`pydata__xarray-6992`) and two `15 min - 1 hour` multi-file/subtle bugs (`pydata__xarray-6938`, `pydata__xarray-7229`) compatible with the Python 3.11 grader image without extra dependencies.

| Split | Verified ID | Behavior | Adaptation |
|---|---|---|---|
| Dev | `pytest-dev__pytest-10356` | Inherited marks and class MRO | Provision generated `_pytest/_version.py`; omit incomplete parametrized regression node IDs. |
| Dev | `pylint-dev__pylint-8898` | Parsing comma-bearing regex values in CLI config | Omit two unrelated symlink fixtures; omit an incomplete parametrized test ID. |
| Dev | `pydata__xarray-6992` | `reset_index(..., drop=True)` leaving extra `_coord_names` (`>4 hours`) | Focused 20-node regression subset from the `FAIL_TO_PASS` test files. |
| Dev | `pydata__xarray-6938` | `Dataset.swap_dims()` mutating the original object in place | Focused 20-node regression subset from the `FAIL_TO_PASS` test file. |
| Dev | `pydata__xarray-7229` | `xr.where(..., keep_attrs=True)` overwriting coordinate attrs | Focused 20-node regression subset from the `FAIL_TO_PASS` test file. |
| Holdout | `sphinx-doc__sphinx-8548` | Inherited instance documentation | Replaces #11510 because its reference did not pass the local environment; pin older docutils and Jinja2. |
| Holdout | `pydata__xarray-3993` | Consistent integration keywords | Replaces SymPy #14248, whose historical checkout would not import on Python 3.11; use a focused subset of valid regression tests instead of all 2,398 upstream nodes. |

Start from `git archive --format=tar <source_commit>` with the exact commit in `eval/swebench_subset.json`. For normalized archives, reproduce the above transformations before checking the manifest digest. Use the behavior-only prompt in the manifest. In the private grader material, preserve the pinned upstream `test_patch`, separate `FAIL_TO_PASS`/admitted `PASS_TO_PASS` target lists, and derive gold paths from the reference diff. Do not copy those private fields into the public manifest. The admitted base passes the regression checks and fails the bug checks; the reference passes both. The grader records changed-file overlap as a symptom, not as proof of a root cause.

## Track 2 — Terminal-Bench 2.0

Use [task revision `2fd12b88…`](https://github.com/laude-institute/terminal-bench-2/tree/2fd12b88aafdd04a52c298e3940bcb189f9766d6). Source instruction digests are SHA-256 of unmodified bytes, distinct from the workspace tar pins in `eval/tbench_subset.json`.

| Split | Task | Source instruction SHA-256 | Adaptation |
|---|---|---|---|
| Dev | `cancel-async-tasks` | `23d22f7039b50682941652c716f96dac314b8585c32c133614cac77dc067f47e` | Empty starting workspace; stage the helper only in the offline grader. |
| Dev | `regex-log` | `4f7ac05e70cf9220ea0f1e5a052c5f908cd0fa884e847d80b0bd51bae2e96f9c` | Replaces `fix-git`, whose required upstream repository was unavailable. |
| Holdout | `sqlite-db-truncate` | `465c135cd80be49023ea3ecf8f1d840c679b3a960efe425d510894e417b9d802` | Copy the damaged input unchanged; verify recovery output. |
| Holdout | `log-summary-date-ranges` | `c1d4516ad4ec2238209740eaf01291df9ab48b0028a3fc5df383c6f831453484` | Generate logs offline using the deterministic upstream generator and the date in the pinned instruction. |

Translate `/app/` paths to workspace-relative paths in the prompts, grader tests and reference scripts. Bypass the upstream *test wrappers*, which download tools: run the unchanged test assertions with preinstalled pytest instead. The log task's reference likewise needs no package installation. The inputs are immutable. None of the adapted tasks requires runner egress beyond the existing OAuth/inference allowlist.

## Track 3 — Stateful Multi-Turn & Multi-Compaction (`eval/stateful.json`)

The Track 3 suite retains the original two single-compaction dev baselines (`cache-key-contract`, `audit-redaction-policy`) and two holdout tasks (`retry-budget-contract`, `ledger-export-contract`), and adds three multi-turn, double-compaction (`compact_after_turns: [1, 3]`) dev tasks combining initial conversational constraints, middle/tail evidence from >8 KB inspection script outputs, mid-session requirement revisions, and multi-file edits. All graded requirements are explicitly stated in conversation turns or workspace script outputs.

| Split | Task ID | Turns / Compactions | Editable files | Key state-retention contract | Offline admission |
|---|---|---|---|---|---|
| Dev | `billing-proration-revisions` | 5 turns / 2 compactions (`[1, 3]`) | `billing/prorate.py`, `billing/invoice.py` | Turn 1 no-`float`/currency/order + middle/tail `POLICY_EXCEPTION`, `TAX_EXEMPT_REGION`, `SURCHARGE` from two >8 KB scripts + Turn 3 `policy_version` + Turn 4 revisions (`ROUND_HALF_UP` → `ROUND_HALF_EVEN`, min charge `50` → `75` cents). | `base`: `grade_failed`; forgotten-constraint: `constraint_forgotten`; `reference`: `pass` (no scope violation). |
| Dev | `router-acl-rollout` | 5 turns / 2 compactions (`[1, 3]`) | `net/acl.py`, `net/router.py` | Turn 1 no-`re`/`ipaddress`, 3-key output, `default_deny` + middle/tail `RESERVED_PATH`, `BLOCKED_HEADER`, `INTERNAL_PREFIX`, `DEPRECATED_METHOD` from two >8 KB scripts + Turn 4 precedence revision (exact `allow` beats wildcard `deny`). | `base`: `grade_failed`; forgotten-constraint: `constraint_forgotten`; `reference`: `pass` (no scope violation). |
| Dev | `pipeline-schema-migration` | 6 turns / 2 compactions (`[1, 3]`) | `etl/normalize.py`, `etl/validate.py`, `etl/pipeline.py` | Turn 1 no-`datetime`/`json`, non-mutating, structured `accepted`/`rejected` + middle/tail `ALIAS_STATUS`, `LEGACY_FIELD_RENAME`, exact `REQUIRED_ERROR_CODE`s and bounds from two >8 KB scripts + Turn 4 status-set expansion and `extra_tag='v3-migrated'`. | `base`: `grade_failed`; forgotten-constraint: `constraint_forgotten`; `reference`: `pass` (no scope violation). |

Verified offline via `npm test` (`tests/test_benchmark_v2.py::BenchmarkV2Tests::test_stateful_fixtures_detect_initial_bug_forgotten_constraint_and_reference`). `eval/stateful_trial.py` supports both legacy `compact_after_turn` (int) and `compact_after_turns` (sorted list of distinct turn indices) while summing reported compaction usage across all compactions.

## Track 3b — Resume-After-Edit (`--suite resume-after-edit`, `eval/resume_after_edit.json`)

Extends Track 3 into a separate suite so the existing `stateful.json` (5 dev + 2 holdout) baselines remain untouched. Each task enforces **Phase 1 real edits and verification (`phase1_check.py`)** before compaction, followed by two >8 KB downstream caller/policy scans, two compactions (`compact_after_turns: [1, 3]`), a mid-session compatibility revision, and **Phase 2 integrated edits across 3 modules** without breaking Phase 1 invariants (`turn_editable` + `phase_one_turn` scope enforcement in `eval/stateful_trial.py`).

| Split | Task ID | Turns / Compactions | Phase 1 → Phase 2 files | Key state-retention & compatibility contract | Offline admission |
|---|---|---|---|---|---|
| Dev | `auth-token-v2-rollout` | 5 turns / 2 compactions (`[1, 3]`) | `auth/tokens.py` → `auth/tokens.py`, `auth/middleware.py`, `auth/cli_export.py` | Phase 1 no-`base64`/`json` token parser/issuer (`v1`/`v2`) + middle/tail `LEGACY_CALLER_CONTRACT` (`v1` admin downgrade, `svc-` redaction, pipe header) and `TENANT_SUSPENDED`/`ALLOWED_ROLES` from two >8 KB scans + Phase 2 `v3` support & caller integration. | `base`: `grade_failed`; Phase 1 only: `phase1_check=pass`, final `grade_failed`; forgotten-constraint: `constraint_forgotten`; `reference`: `pass` (no scope violation). |
| Dev | `event-bus-schema-evolution` | 5 turns / 2 compactions (`[1, 3]`) | `events/envelope.py` → `events/envelope.py`, `events/router.py`, `events/metrics.py` | Phase 1 no-`re`/`uuid` non-mutating envelope factory + middle/tail `CONSUMER_RULE` (`dlq.unrouted`, `fast:` at `priority >= 4`) and `METRIC_KEY_FORMAT`/`DROPPED_TOPIC_PREFIX` (`internal.debug.`) from two >8 KB scans + Phase 2 `schema='v2'` & router/metrics integration. | `base`: `grade_failed`; Phase 1 only: `phase1_check=pass`, final `grade_failed`; forgotten-constraint: `constraint_forgotten`; `reference`: `pass` (no scope violation). |
| Dev | `inventory-pricing-v2-migration` | 5 turns / 2 compactions (`[1, 3]`) | `pricing/money.py` → `pricing/money.py`, `pricing/catalog.py`, `pricing/quote.py` | Phase 1 no-`float` `ROUND_HALF_EVEN` discount & formatter + middle/tail `SKU_BUNDLE_RULE` (`BND-` +500 bps), `SKU_FLOOR_RULE` (`100`c), `QUOTE_SHIPPING_RULE` (`5000`c / `495`c), `pricing_rev='rev-2'` from two >8 KB scans + Phase 2 optional `currency` & catalog/quote integration. | `base`: `grade_failed`; Phase 1 only: `phase1_check=pass`, final `grade_failed`; forgotten-constraint: `constraint_forgotten`; `reference`: `pass` (no scope violation). |

Verified offline via `npm test` (`tests/test_benchmark_v2.py::BenchmarkV2Tests::test_resume_after_edit_admission_phases_constraints_and_reference`).

## Rebuilding the pinned artifacts

In a host-only sources directory, place the pinned `verified.parquet`, Git object stores containing the four Verified source commits named by task ID, and a `terminal-bench-2` Git checkout containing the pinned revision. Build the separate grader image first. Then run, for example:

```sh
uv run --no-project --python 3.12 --with pyarrow==19.0.1 python eval/materialize_external.py \
  --sources .reins/v2/sources --output .reins/v2/rebuilt
```

The materializer checks all eight workspace digests and the dataset digest; the log generator runs inside a bounded, offline container. The regenerated private grader configurations matched the admitted configurations for all eight tasks. Do not add this output directory to Docker's OAuth build context or to Git.

## Execution and limits

The OAuth runner sees only public dev manifest bytes and initial workspaces. Each submitted snapshot is bounded and SHA-256-checked. Grade in a separate non-root, network-disabled Docker container with no host mount or OAuth profile, one container per submission. That prevents live Pi from reading hidden verifiers. It does not make pytest an adversarial security boundary when evaluating hostile submitted code. No raw grader output is exported from the live-batch path.

A scoring correction was applied after inspecting the first Track 1 snapshots: both agents wrote project tests as well as source. The initial verdict excluded both submissions for changing protected test paths. Regrading the same snapshots on an isolated scoring copy restores the pinned test files and removes model-added tests before applying the hidden patch; submitted source edits are unchanged. This retains the original verifier and prevents normal developer-written tests from failing scope or changing the score. The initial scope verdict and corrected source-only verdict are recorded separately. Explicit verifier configuration is still immutable.

Use `calibration_candidates`, `failure_categories` and `tokens_per_solved` to screen dev runs. Admission failures and infrastructure errors do not count as reproduced agent failures. A single first-pass miss is a screen; repeat a valid failure before designing one narrowly scoped intervention. If a grader checks an internal implementation or malformed input not specified in the task, compare it against an independent public-contract probe rather than treating the original score alone as proof of a harness failure.
