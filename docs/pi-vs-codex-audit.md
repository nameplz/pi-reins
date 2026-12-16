# Pi 1.9.1 vs Codex CLI 0.174.0 — Post-Benchmark Audit & Harness Fixes

This document records the four offline investigations and harness upgrades following the initial 48-run paired benchmark (`cbc5269`). No live OAuth/model calls were run; all original artifacts under `.reins/v2/pi-vs-codex/` and all holdout splits remain untouched.

---

## 1. SWE-bench Dual Grading (Public Contract vs Upstream) & 20-Submission Offline Re-Grade

`eval/external_grade.py`, `eval/grade_external_batch.py`, `eval/materialize_external.py`, and `eval/swebench_contracts.py` now separate **public-contract grading** (`public_contract_status`, `public_contract_failure_category`) from **upstream test grading** (`upstream_status`, `upstream_failure_category`) on every SWE-bench submission.

All 20 preserved submissions in `.reins/v2/pi-vs-codex/swebench-submissions/` (SHA-256 verified against `.reins/v2/pi-vs-codex/swebench.jsonl`) were re-graded offline in the credential-free, network-disabled `pi-reins-grader:v2` container (output stored locally in `.reins/v2/pi-vs-codex-regrade/swebench-dual-graded.jsonl`):

| Task ID | Pi (stock) Upstream | Codex Upstream | Pi (stock) Public Contract | Codex Public Contract | Diagnosis |
|---|---:|---:|---:|---:|---|
| `pytest-dev__pytest-10356` | 0/2 | 0/2 | **0/2** | **0/2** | Genuine semantic bug (MRO reversal in all 4 submissions). |
| `pylint-dev__pylint-8898` | 0/2 | 0/2 | **2/2** | **2/2** | Upstream `test_csv_regex_error` checks malformed-regex argparse diagnostics omitted from the original prompt. |
| `pydata__xarray-6992` | 0/2 | 0/2 | **2/2** | **2/2** | Upstream checks 12 broader `reset_index` nodes beyond the prompt's `drop=True` coordinate consistency scope. |
| `pydata__xarray-6938` | 0/2 | 0/2 | **2/2** | **2/2** | Both CLIs fixed `Dataset.swap_dims()` non-mutation; upstream also tests direct `IndexVariable` copy internals. |
| `pydata__xarray-7229` | 0/2 | 0/2 | **2/2** | **2/2** | Both CLIs preserved coordinate attrs on DataArray `xr.where`; upstream also tests scalar/constant branches. |
| **Total (20 submissions)** | **0/10 (0%)** | **0/10 (0%)** | **8/10 (80%)** | **8/10 (80%)** | **16/20 upstream `partial_fix` outcomes were prompt-to-upstream scope mismatches; both CLIs tied 8/10 on public contracts.** |

The four Dev prompts in `eval/swebench_subset.json` were updated to explicitly mention the broader upstream expectations for future runs (without altering `archive_sha256`, `source_commit`, or Holdout entries).

---

## 2. Medium-Difficulty Independent Dev Suite (`--suite medium-dev`)

To bridge the gap between 100%-ceiling tasks (Maintenance, Resume-after-edit, Terminal-Bench) and 0%-floor upstream SWE-bench tasks, `eval/medium_dev.json` adds four deterministic, 4-file Dev tasks with behavior-only prompts and independent graders (`tests/test_medium_dev.py`):

| Task ID | Editable files (4 each) | Core engineering difficulty | Offline admission |
|---|---|---|---|
| `cron-scheduler-semantics` | `sched/{parser,matcher,planner,api}.py` | Cron range/step parsing, Sunday `7→0`, DOM/DOW OR-vs-AND semantics, leap years, impossible-date detection. | `base`: `grade_failed`; `reference`: `pass` |
| `dep-graph-backtracking-resolver` | `pkg/{spec,graph,lockfile,resolver}.py` | Caret semver (`0.x`/`0.0.x`), backtracking conflict resolution, `CycleError` detection, deterministic topo sort. | `base`: `grade_failed`; `reference`: `pass` |
| `log-query-dsl-aggregations` | `query/{lexer,ast_nodes,evaluator,engine}.py` | Recursive-descent DSL (`NOT > AND > OR`, escapes, dotted paths, safe `None`/type comparisons), `p95` group-by. | `base`: `grade_failed`; `reference`: `pass` |
| `mini-kv-wal-compaction` | `kv/{codec,wal,compactor,store}.py` | CRC32-framed WAL, torn-tail crash truncation vs mid-log `CorruptionError`, tombstones, atomic `os.replace` compaction. | `base`: `grade_failed`; `reference`: `pass` |

---

## 3. Historical packaging diagnostics (`PackError`) & Plan-Hash Resume (`--resume`)

- **`eval/external_trial.py`**: `pack()` now raises `PackError` carrying structured diagnostics (`pack_stage`, `exception_type`, `errno`, `workspace_file_count`, `workspace_bytes`, `dest_free_bytes`, `dest_total_bytes`), unlinks any partial tar, and verifies the written tar's SHA-256 immediately per trial. `run_submission()` attaches `pack_diagnostics` and classifies `errno.ENOSPC` as `pack_enospc` instead of generic `submission_invalid`.
- **`eval/run.py`**: Added deterministic `compute_plan_hash()` (`plan_hash` emitted in experiment headers) and `--resume <interrupted.jsonl>` (`load_resumable_state()`), to validate `plan_hash` and preserve valid completed slots from the earlier run. The current runner keeps completed `grade_failed` and `scope_violation` rows, verifies submission tar SHA-256s, and refuses corrupt tarballs unless the operator opts into quarantine. If the ledger records a prior attempt and its submission directory is missing, `--resume-attempts` exits with code 2. [Current resume behavior](evaluation.md#current-v3-grading-and-admission)

---

## 4. `Resume-after-edit` Usage Double-Counting & Tool Error Taxonomy Audit

### A. Confirmed Codex CLI 0.174.0 Multi-Turn Usage Double-Counting Bug

An offline localhost Responses-API stub test running `codex exec` (Turn 1 returning `input_tokens=1000, cached_tokens=500, output_tokens=100`) followed by `codex exec resume <thread_id>` (Turn 2 returning `input_tokens=2000, cached_tokens=1000, output_tokens=200`) produced:

- Turn 1 `turn.completed.usage`: `input_tokens=1000, cached_input_tokens=500, output_tokens=100`
- Turn 2 `turn.completed.usage`: **`input_tokens=3000, cached_input_tokens=1500, output_tokens=300`** (`1000 + 2000`, `500 + 1000`, `100 + 200`)

**Root cause**: `codex-cli 0.174.0` emits **session-cumulative `total_token_usage`** in `turn.completed.usage` on resumed threads. Previously, `eval/stateful_trial.py` concatenated all 5 turn streams (`b''.join(streams)`) and `eval/codex_adapter.py` summed every `turn.completed.usage` across all 5 turns (`S_1 + S_2 + S_3 + S_4 + S_5`), inflating 5-turn `Resume-after-edit` Codex tokens by roughly **~3×** (bounded mathematically between `1×` and `5×` depending on per-turn weight; exact Turn-5-only values cannot be reconstructed retroactively because raw per-turn streams are intentionally not persisted).

**Fix**: `eval/codex_adapter.py` now retains only the **latest `turn.completed.usage` per `thread_id`** (and reads `cache_write_input_tokens` directly). Single-turn runs (`Maintenance`, `Terminal-Bench`, `SWE-bench`) had only 1 `turn.completed` per trial and were **unaffected**.

**Impact on the 48-row benchmark interpretation**:
- Reported (buggy 5-turn sum): Codex `Resume-after-edit` = `5,114,368` tokens (~`$1.458` API-equivalent) vs Pi = `385,838` tokens (~`$0.338`); overall Codex ~`$3.22` vs Pi ~`$1.58`.
- Estimated true range for `Resume-after-edit` (dividing by ~`3.0×` for 5-turn cumulative summation): Codex `~1.7M` tokens (~`$0.49` API-equivalent), bringing overall 48-row Codex API-equivalent cost down from `$3.22` to **`~$2.25` vs Pi `$1.58`** (still higher due to Codex's larger base prompt/tool context, which is independently visible on single-turn `Maintenance` where Codex used `398k` vs Pi's `57k` tokens).

### B. Tool Error Taxonomy Audit

Across all 48 runs, **both Pi and Codex had `0` `edit_errors`**. Of the 35-error gap in raw `tool_errors` (Codex `80` vs Pi `45`), **30 occurred on SWE-bench** (`66` vs `36`). Because Codex executes file searches (`rg`/`grep`) and reproduction `pytest` runs as shell `command_execution` items (where exit code `1` is a normal "no match" or expected failing bug reproduction) rather than native `read` tools, raw `tool_errors` conflated exploratory non-zero shell exits with genuine tool/edit failures.

`eval/codex_adapter.py`, `eval/run.py`, and `eval/report.py` now separately report `shell_nonzero_exits`, `non_shell_tool_errors`, and `edit_errors` alongside `tool_errors` for apples-to-apples comparisons.
