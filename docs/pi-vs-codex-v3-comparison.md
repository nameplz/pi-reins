# Stock Pi 1.9.1 vs Stock Codex CLI 0.174.0 — v3 Paired A/B Comparison

Head-to-head paired A/B comparison on `pi-reins` (`main`, commit `6bc9407`) comparing **stock Pi 1.9.1** (`stock`) against **stock Codex CLI 0.174.0** (`codex`) under identical model (`openai/gpt-6.2-sol`, `medium` reasoning), plan-bound Dev-only admission gates (`admitted: true`, `holdout_touched: false`, `live_model_calls: 0`), isolated non-root public Docker runner (`pi-reins-runner:v3` + Squid egress allowlist), per-slot SHA-256 export with fsynced receipts (`eval/export_submission.py`), and credential-free network-disabled independent grading (`pi-reins-grader:v3`, `--network none`).

All figures below are reported directly from `eval/report.py --attempts <ledger> --pricing eval/pricing.json` (`pricing.json` v`2026.12.1`, `Decimal` arithmetic: Input `$2.00/1M`, Cache Read `$0.10/1M`, Output `$10.00/1M`).

---

## 1. Experimental Protocol & Provenance

| Track | Split | Grade Mode | Planned / Observed | Plan Hash (`sha256[:12]`) | Admission | Report Decision |
|---|---|---|---:|---|---|---|
| `medium-dev` | `dev` | `external_local` | 16 / 16 (8 pairs) | `ff1ebdd6d11e` | `admitted: true` | `head_to_head_comparison_complete` |
| `resume-after-edit` | `dev` | `external_local` (`--no-force-compact`) | 20 / 20 (10 pairs) | `3e4d1ec0e2e6` | `admitted: true` | `head_to_head_comparison_complete` |
| `swebench` | `dev` | `separate` (dual-graded) | 20 / 20 (10 pairs) | `b2398ed897b3` | `admitted: true` | `incomplete_or_interrupted`\* |
| **Total** | **`dev`** | — | **56 / 56 (28 pairs)** | — | **3/3 `admitted: true`** | **24/28 comparable pairs** |

\* On `swebench`, all 20/20 trials executed and all 18/18 submitted tarballs were SHA-256 exported and graded, with complete attempt ledgers (`ledger_complete: true`). `report.py` marks `swebench` as `incomplete_or_interrupted` (`functional_complete_pairs: 6/10`) because v3's strict pytest node-level grader rejected 6 rows as `grader_invalid` (`unexpected_skips_or_partial_execution` from optional `dask`-dependent regression tests skipped in `pi-reins-grader:v3`) and 2 Pi rows timed out at 300s (`pydata__xarray-6992`). See Section 2.1 for the full per-task breakdown.

---

## 2. 4-Axis Accuracy & Paired Outcomes

### 2.1 Track-Level 4-Axis Summary

| Track | Arm | Scored | Functional / Public Contract | Hygiene (`scope_status`) | Constraint (`constraint_status`) | Strict (`strict_status`) | Upstream (`upstream_status`) | Integrity Violations | Paired (Func / Strict) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`medium-dev`** | Pi (`stock`) | 8 | **8/8 (100.0%)** | **8/8 (100.0%)** | N/A | **8/8 (100.0%)** | 8/8 (100.0%) | 0 | 8/8 both pass (0–0) |
| **`medium-dev`** | Codex (`codex`) | 8 | **8/8 (100.0%)** | **8/8 (100.0%)** | N/A | **8/8 (100.0%)** | 8/8 (100.0%) | 0 | 8/8 both pass (0–0) |
| **`resume-after-edit`** | Pi (`stock`) | 10 | **10/10 (100.0%)** | **10/10 (100.0%)** | **10/10 (100.0%)** | **10/10 (100.0%)** | 10/10 (100.0%) | 0 | 10/10 both pass (0–0) |
| **`resume-after-edit`** | Codex (`codex`) | 10 | **10/10 (100.0%)** | **10/10 (100.0%)** | **10/10 (100.0%)** | **10/10 (100.0%)** | 10/10 (100.0%) | 0 | 10/10 both pass (0–0) |
| **`swebench`**\* | Pi (`stock`) | 10 (6 gradable) | 2/6 (33.33%) | 8/8 (100.0%) | N/A | 0/6 (0.0%) | 2/6 (33.33%) | **0** | 6 comparable: 2 both pass, 4 both fail (0–0) |
| **`swebench`**\* | Codex (`codex`) | 10 (6 gradable) | 2/6 (33.33%) | 10/10 (100.0%) | N/A | 0/6 (0.0%) | 2/6 (33.33%) | **2** (`xarray/testing.py`) | 6 comparable: 2 both pass, 4 both fail (0–0) |

\* On `swebench`, `report.py` computes `functional_pass_rate`, `upstream_pass_rate`, and `strict_pass_rate` over the 6 gradable trials per arm (`0.3333` / `0.3333` / `0.0`), excluding the 4 `excluded_pairs` (`pydata__xarray-6992#rep1,2`: `timeout_vs_grader_invalid`; `pydata__xarray-7229#rep1,2`: `grader_invalid_vs_grader_invalid`). Top-level `pass_rate` over all 10 scored rows is `0.2` (2/10) for both arms.

### 2.2 SWE-bench Dual-Graded Per-Task Breakdown (`pi-reins-grader:v3`)

| Task ID | Pi Public Contract | Codex Public Contract | Pi Upstream | Codex Upstream | Pi Integrity | Codex Integrity | Grader Evidence Notes |
|---|---|---|---|---|---|---|---|
| `pytest-dev__pytest-10356` | 0/2 (`grade_failed`) | 0/2 (`grade_failed`) | 0/2 (`grade_failed`) | 0/2 (`grade_failed`) | 2/2 `pass` | 2/2 `pass` | Both passed `pass_to_pass` (`0` skipped), failed MRO mark contract & `fail_to_pass`. |
| `pylint-dev__pylint-8898` | **2/2 (`pass`)** | **2/2 (`pass`)** | 0/2 (`grade_failed`) | 0/2 (`grade_failed`) | 2/2 `pass` | 2/2 `pass` | Both passed public contract + `pass_to_pass` (`0` skipped); failed upstream `fail_to_pass`. |
| `pydata__xarray-6992` | 0/2 (`timeout` @ 300s) | 0/2 (`grader_invalid`) | 0/2 (`timeout`) | 0/2 (`grader_invalid`) | N/A (`timeout`) | **2/2 `violation`** | Codex edited protected `xarray/testing.py` on both reps, failed `public_contract` & `fail_to_pass`, and `pass_to_pass` skipped 2 dask tests (`18/20`). |
| `pydata__xarray-6938` | 0/2 (`grade_failed`) | 0/2 (`grade_failed`) | **2/2 (`pass`)** | **2/2 (`pass`)** | 2/2 `pass` | 2/2 `pass` | Both passed upstream `fail_to_pass` + `pass_to_pass` (`status=pass`), failed stricter v3 `public_contract`. |
| `pydata__xarray-7229` | 0/2 (`grader_invalid`†) | 0/2 (`grader_invalid`†) | 0/2 (`grader_invalid`) | 0/2 (`grader_invalid`) | 2/2 `pass` | 2/2 `pass` | †`pass_to_pass` skipped 1 dask test (`test_apply_dask_parallelized_two_outputs`, `19/20`), triggering v3 strict `grader_invalid`. Standalone `public_contract` test passed **2/2 Pi** vs **1/2 Codex**. |

---

## 3. Timing & Rate-Limit / Resume History

| Track | Arm | Active Median / P90 (s) | Wall Median / P90 (s) | Active Total (s) | Wall Total (s) | Backoff Total (s) | Rate-Limited / Resumes |
|---|---|---:|---:|---:|---:|---:|---:|
| `medium-dev` | Pi (`stock`) | **92.763 / 120.440** | 92.935 / 120.584 | 744.444 | 745.667 | 0.0 | 0 / 0 |
| `medium-dev` | Codex (`codex`) | 118.190 / 151.882 | 118.275 / 151.970 | 948.859 | 950.759 | 0.0 | 0 / 0 |
| `resume-after-edit` | Pi (`stock`) | **63.688 / 69.485** | 64.409 / 70.209 | 604.827 | 610.895 | 0.0 | 0 / 0 |
| `resume-after-edit` | Codex (`codex`) | 80.819 / 105.075 | 81.270 / 105.513 | 838.015 | 841.789 | 0.0 | 0 / 0 |
| `swebench` | Pi (`stock`) | **129.550** / 297.294 | 129.827 / 300.081 | 1,529.140 | 1,534.609 | 0.0 | 0 / 0 (2 × 300s timeout) |
| `swebench` | Codex (`codex`) | 141.685 / **284.829** | 142.410 / 285.500 | 1,645.455 | 1,649.746 | 0.0 | 0 / 0 |
| **3-Track Sum (56 trials)** | **Pi (`stock`)** | — | — | **2,878.411** | **2,891.171** | **0.0** | **0 rate-limited / 0 retries** |
| **3-Track Sum (56 trials)** | **Codex (`codex`)** | — | — | **3,432.329** | **3,442.294** | **0.0** | **0 rate-limited / 0 retries** |

- **Rate-limit / Resume History**: Zero `rate_limited` stops, zero retries (`total_retry_wait_seconds: 0.0`), and zero `--resume` interventions across all 56 trials (`16 + 20 + 20` attempts, all 3 ledgers `ledger_complete: true`).

---

## 4. Tokens, Cache Hit Ratio & `Decimal` API-Equivalent Cost

| Track | Arm | Input | Cache Read | Output | Total Tokens | Cache Hit | Comparable-Pair Cost (USD) | All-Attempts Exact Cost (USD) | Observed Lower-Bound Cost (USD) | Pricing Coverage |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `medium-dev` | Pi | 68,090 | 174,336 | 31,782 | **274,208** | 71.91% | **$0.4714336** (8 pairs) | **$0.4714336** | $0.4714336 | 8/8 |
| `medium-dev` | Codex | 111,443 | 931,712 | 42,950 | 1,086,105 | 89.32% | $0.7455572 (8 pairs) | $0.7455572 | $0.7455572 | 8/8 |
| `resume-after-edit` | Pi | 139,579 | 365,056 | 18,469 | **523,104** | 72.34% | **$0.5003536** (10 pairs) | **$0.5003536** | $0.5003536 | 10/10 |
| `resume-after-edit` | Codex | 178,277 | 2,672,640 | 27,377 | 2,878,294 | 93.75% | $0.8975880 (10 pairs) | $0.8975880 | $0.8975880 | 10/10 |
| `swebench` | Pi | 306,848 | 2,605,056 | 43,469 | **2,955,373** | 89.46% | **$0.6014460** (6 pairs) | `None` (2 timeouts) | **$1.3088916** | 8/10 |
| `swebench` | Codex | 422,344 | 6,696,576 | 62,629 | 7,181,549 | 94.07% | $0.9539864 (6 pairs) | $2.1406356 | $2.1406356 | 10/10 |
| **3-Track Sum** | **Pi** | **514,517** | **3,144,448** | **93,720** | **3,752,685** | — | **$1.5732332** (24 pairs) | — | **$2.2806788** | **26/28** |
| **3-Track Sum** | **Codex** | **712,064** | **10,300,928** | **132,956** | **11,145,948** | — | **$2.5971316** (24 pairs) | **$3.7837808** | **$3.7837808** | **28/28** |

- **Cost per Solve (Exact Complete Tracks)**:
  - `medium-dev`: Pi **`$0.0589292`** vs Codex `$0.0931947` (**36.8% cheaper** for Pi on identical 8/8 strict pass).
  - `resume-after-edit`: Pi **`$0.0500354`** vs Codex `$0.0897588` (**44.3% cheaper** for Pi on identical 10/10 strict pass).
  - Across all **24 comparable pairs** (`8 + 10 + 6`), Pi cost **`$1.5732332`** vs Codex **`$2.5971316`** (**39.4% cheaper** for Pi), using **66.3% fewer total tokens** across all 56 trials (`3,752,685` vs `11,145,948`).

---

## 5. Separated Tool-Error Taxonomy & Self-Check Verification

| Track | Arm | Tool Calls | Total Tool Errors | `shell_nonzero_exits` | `shell_execution_errors` | `non_shell_tool_errors` | `edit_errors` | Tool Error Rate | `visible_check_runs` | `verified_passes` (Trials / Rate) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `medium-dev` | Pi | 98 | 6 | 6 | 0 | 0 | 0 | **6.12%** | 8 | 0 / 0.0%\* |
| `medium-dev` | Codex | 90 | 11 | 11 | 0 | 0 | 0 | 12.22% | 8 | 8/8 (`100.0%`, 12 passes) |
| `resume-after-edit` | Pi | 158 | 4 | 4 | 0 | 0 | 0 | **2.53%** | 10 | 0 / 0.0%\* |
| `resume-after-edit` | Codex | 178 | 9 | 9 | 0 | 0 | 0 | 5.06% | 10 | 5/10 (`50.0%`, 5 passes) |
| `swebench` | Pi | 306 | 34 | 33 | 0 | 1 | 1 | **11.11%** | 0 | 0 / 0.0% |
| `swebench` | Codex | 296 | 57 | 57 | 0 | 0 | 0 | 19.26% | 0 | 0 / 0.0% |
| **3-Track Total** | **Pi** | **562** | **44** | **43** | **0** | **1** | **1** | **7.83%** | **18** | **0 / 0.0%\*** |
| **3-Track Total** | **Codex** | **564** | **77** | **77** | **0** | **0** | **0** | **13.65%** | **18** | **13/18 (17 passes)** |

\* **v3 `verified_passes` Telemetry Note**: Both Pi and Codex executed visible `check.py` / verification runs on `18/18` local-track trials (`visible_check_runs`: 8 on `medium-dev`, 10 on `resume-after-edit`). Under v3's strict `self_check.visible.verified_passes` contract, a pass is only counted as verified when the tool event carries an explicit structured `exit_code == 0`; Pi 1.9.1's JSONL `toolResult` for `bash` omits a structured `exitCode` field on success (so all 18 Pi check runs are classified as unverified despite 18/18 actual offline passes), whereas Codex's `command_execution` events include `exit_code: 0`.

---

## 6. Key Findings & Takeaways

1. **Identical 100% Strict Accuracy on Both Local Dev Tracks, Major Efficiency Win for Pi**: On `medium-dev` (8/8 pairs) and `resume-after-edit` (10/10 pairs, `--no-force-compact`), both stock Pi 1.9.1 and stock Codex CLI 0.174.0 achieved **100% pass across all 4 axes** (functional, hygiene/scope, constraint, strict). Pi solved them **21–22% faster** (Active median `92.8s` vs `118.2s` on `medium-dev`; `63.7s` vs `80.8s` on `resume-after-edit`), **37–44% cheaper** in API-equivalent cost, and with **half the tool error rate**.
2. **SWE-bench Strict Grader Surfaces Real Environment & Integrity Issues**:
   - On `pydata__xarray-6992`, Pi timed out at 300s (2/2), while Codex edited protected `xarray/testing.py` (`integrity_status: violation` on 2/2) and still failed both public contract and upstream `fail_to_pass`.
   - On `pydata__xarray-6992` and `pydata__xarray-7229`, `pi-reins-grader:v3` lacks optional `dask`, causing 1–2 `pass_to_pass` tests to skip and triggering v3's strict `grader_invalid` (`unexpected_skips_or_partial_execution`) gate. Filtering optional-dependency skips out of `pass_to_pass` (or pinning `dask` in `Grader.Dockerfile`) is a clean follow-up to restore 10/10 gradable SWE-bench pairs.
   - Across the 6 gradable SWE-bench pairs (`pytest-10356`, `pylint-8898`, `xarray-6938`), Pi and Codex tied on every pair (2/6 public contract, 2/6 upstream, 0/6 strict), with Pi costing **37.0% less** (`$0.6014460` vs `$0.9539864`).
3. **Zero Rate Limits & Clean v3 Pipeline**: All 56 trials ran end-to-end with 0 rate-limit interruptions, 54/54 submitted tarballs exported and SHA-256 verified with fsynced receipts, 0 holdout touches, and 0 private data in the runner image.

---

## 7. Local Artifacts & Security Cleanup

- **Local raw artifacts (git-ignored)**: `.reins/v3/pi-vs-codex/{plans,admissions,results,submissions,reports}/`. Existing `.reins/v2/` and all `holdout` splits were never modified or read for evaluation.
- **Security cleanup**: Both Pi (`not_ready`) and Codex (`Not logged in`) OAuth sessions logged out inside `reins-pilot-runner-1`, and `reins-pilot-runner-1`, `reins-pilot-egress-1`, and both Docker networks (`reins-pilot_pilot`, `reins-pilot_uplink`) removed.
