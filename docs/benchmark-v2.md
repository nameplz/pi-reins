# Benchmark v2 — Multi-Track Evaluation Design

Benchmark v2 addresses the ceiling effect observed in the `0.1.0` pilot, where stock Pi 1.9.1 with `openai/gpt-6.2-sol` passed 100% of all small single-file and hand-guided maintenance fixtures. It keeps the existing non-root Docker isolation, Squid egress allowlist (`auth.openai.com`, `api.openai.com`), disposable OAuth profile, and no-transcript telemetry rules unchanged.

This page describes the historical v2 design and commands. Current admission requires a Dev-only plan and rejects holdout. SWE-bench and Terminal-Bench remain unadmitted pending Docker reference checks. [Current evaluation protocol](evaluation.md#current-v3-grading-and-admission)

Live results, scoring corrections, and the extension gate are recorded in [Benchmark v2 results](benchmark-v2-results.md).

## Tracks

| Track | Suite flag | Adapter | Source & purpose |
|---|---|---|---|
| **Track 1 — Real-Repo Hard Fix** | `--suite swebench` | `eval/swebench_adapter.py` | Curated subset from **SWE-bench Verified (`1-4 hours`)**, **SWE-bench-Live**, or **SWE-bench Pro**. No file paths or implementation hints in prompts; hidden `test_patch` is applied externally after Pi exits. |
| **Track 2 — CLI / Debugging / Recovery** | `--suite tbench` | `eval/tbench_adapter.py` | Curated software-debugging and recovery tasks from **Terminal-Bench 2.0**. The adapter keeps `tests/` out of the agent workspace and exposes its staged path to the verifier through `TEST_DIR`. Actual grader isolation is required before live external runs. |
| **Track 3 — Stateful Multi-Turn & Compaction** | `--suite stateful` | `eval/stateful_trial.py` | 4 self-contained multi-turn fixtures (`eval/stateful.json`: 2 `dev`, 2 `holdout`). Turn 1 gives conversational-only constraints (not written to disk), Turn 2 forces noisy output and triggers compaction (`keepRecentTokens: 0`), Turn 3 requests the feature without repeating Turn 1's rules. |

## Failure Taxonomy (`failure_category`)

Every v2 run records both `status` and a structured `failure_category` so harness interventions target observed root causes instead of guesses:

- `localization_miss`: Track 1 `FAIL_TO_PASS` failed and modified files had zero overlap with `gold_files`.
- `regression_introduced`: Track 1 `PASS_TO_PASS` existing tests broke.
- `partial_fix`: Track 1 `FAIL_TO_PASS` failed after touching relevant files, or Track 3 functional grade failed while constraints held.
- `constraint_forgotten`: Track 3 Turn-1 conversational constraints were violated after compaction.
- `test_failed`: Track 2 hidden `tests/` verifier exited non-zero.
- `patch_apply_failed`: Track 1 hidden `test_patch` could not apply cleanly onto the agent's workspace.
- `scope_violation`, `timeout`, `pi_failed`, `invalid_jsonl`, `grader_timeout`.

`eval/report.py` aggregates `pass_rate`, `failure_categories`, `tokens_per_solved`, and (for stock-only v2 runs) `calibration_candidates` (tasks where stock pass rate < 1.0).

## ChatGPT Plus Quota-Saving Protocol

1. **Stock Calibration (1 repeat per dev task)**: Run `--stock-only --split dev --repeats 1` first. Drop tasks that stock Pi solves trivially and keep only tasks in `calibration_candidates` (or with clear tool/token waste).
2. **Confirm one failure mechanism**: Finish one stock-only dev calibration on every track. A single miss only screens a task in; `calibration_candidates` requires a fully scored batch and a known functional failure. Check `decision`, the row status, and `failure_category`, then repeat the promising stock task in a separate bounded batch and require the same functional failure with a valid grader to recur. Categories are symptoms, not causal proof: a missing function can also fail the constraint grader. Only then design one narrowly triggered public Pi extension.
3. **Paired Dev A/B → Holdout**: Run paired `--split dev --repeats 2` on the calibrated subset. Advance to `--split holdout` only if the dev gate passes (`>= 2` paired functional wins, `0` regressions, `0` candidate scope violations, `<= 20%` time/token overhead).

## Historical commands for each track

### Track 3 (`stateful`) — Original local calibration

```sh
docker compose -f eval/docker/compose.yml exec -T runner python3 eval/run.py \
  --agent-dir /tmp/reins-home/agent --model openai/gpt-6.2-sol \
  --https-proxy http://egress:8080 --thinking medium --suite stateful \
  --stock-only --split dev --repeats 1 --seconds 180 \
  --output /tmp/reins-home/stateful-cal.jsonl --confirm-isolated-and-authorized
```

### Track 3 first stock calibration

Pi 1.9.1, `openai/gpt-6.2-sol`, medium, `--split dev --repeats 1 --seconds 180`. Each trial completed three turns and one manual compaction; both passed the independent functional and constraint graders and produced a successful visible-check marker. No candidate or holdout was run.

| Task | Status | Seconds | Pi-reported total tokens (includes summary) |
|---|---|---:|---:|
| `cache-key-contract` | pass | 42.425 | 15,894 |
| `audit-redaction-policy` | pass | 32.033 | 21,966 |

`calibration_candidates: []`; `failure_categories: {}`; `tokens_per_solved: 18930.0`; `decision: baseline_observed_no_candidate_comparison`. No retries or tool errors were recorded. This is a two-task screen, not an estimate of general constraint retention or evidence for an extension. The raw run metrics are local in `.reins/stateful-cal.jsonl`; no transcripts were exported. The [results](benchmark-v2-results.md) cover the later Track 1 and 2 live batches and the gated dev comparison.

### Tracks 1 and 2 — Submit publicly, grade offline

See [the admission record](benchmark-v2-admission.md) and the digest-pinned public manifests `eval/swebench_subset.json` and `eval/tbench_subset.json`. They contain only task identity, split, source revision, prompt and workspace archive pin. Filter to dev before staging. Copy only those manifest bytes and their pinned archives into the runner's `/tmp` using stdin, not host mounts. Do not stage any private verifier or reference file there.

Example for SWE-bench (Terminal-Bench uses `--suite tbench --tbench-root /tmp/v2/archives` and a separate manifest and output directory):

```sh
docker compose -f eval/docker/compose.yml exec -T runner python3 eval/run.py \
  --agent-dir /tmp/reins-home/agent --model openai/gpt-6.2-sol \
  --https-proxy http://egress:8080 --thinking medium --suite swebench \
  --manifest /tmp/v2/swebench.json --swebench-root /tmp/v2/archives \
  --submission-dir /tmp/v2/submissions/swebench --stock-only --split dev --repeats 1 \
  --seconds 300 --output /tmp/v2/swebench-submitted.jsonl --confirm-isolated-and-authorized
```

An output row of `submitted` is not a pass. Export the bounded submission tars and aggregate metrics without extracting or executing submissions on the host. Stop or pause the OAuth runner before grading; if another stock confirmation is warranted, resume the same disposable login only for that bounded batch. Keep private verifiers out of the runner and log out and tear it down at the end. The separate docker image is built with `docker build -f eval/docker/Grader.Dockerfile -t pi-reins-grader:v2 .`. Then run `eval/grade_external_batch.py` with the exact staged `--manifest`, `--archives`, `--private`, `--submissions`, `--metrics`, and a fresh `--output`. It uses one offline Docker sandbox per submission. Run `eval/report.py` on the graded JSONL only. The previously added inline adapters are not a supported live path for these external suites.
