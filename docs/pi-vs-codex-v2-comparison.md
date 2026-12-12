# Stock Pi 1.9.1 vs Stock Codex CLI 0.174.0 — v2 Re-Verification Comparison

Paired head-to-head comparison on commit `e65d9d6` with identical model (`gpt-6.2-sol`, `medium` reasoning), isolated non-root Docker runner (`reins-pilot-runner-1`), Squid egress allowlist (`auth.openai.com`, `api.openai.com`, `chatgpt.com`), and credential-free network-disabled independent grader (`pi-reins-grader:v2`).

This run re-evaluates three tracks (**48 new trials**) with:
1. Fixed Codex CLI 0.174.0 multi-turn cumulative usage deduplication (`eval/codex_adapter.py`),
2. Dual SWE-bench grading (Public Contract vs Upstream Test Selection) and aligned Dev prompts (`eval/swebench_contracts.py`, `eval/swebench_subset.json`),
3. New 4-file `medium-dev` suite (`eval/medium_dev.json`),
4. Separated tool-error taxonomy (`shell_nonzero_exits`, `non_shell_tool_errors`, `edit_errors`), per-task SHA-256 submission export, and `plan_hash`-verified `--resume`.

Previous single-turn tracks (`Maintenance`, `Terminal-Bench`) from `cbc5269` were unaffected by multi-turn usage double-counting and are shown separately as verified v1 reference rows.

---

## 1. Functional Outcomes

| Track | Pi (stock) Pass | Codex Pass | Pi Public Contract | Codex Public Contract | Notes |
|---|---:|---:|---:|---:|---|
| **Medium-Dev (v2)** | 0/8 (0.0%)\* | 6/8 (75.0%)\* | — | — | \*All 8 Pi runs & 2 Codex runs (`log-query-dsl-aggregations`) hit strict `scope_violation` despite 8/8 `python3 check.py` passes (see note below). |
| **Resume-after-edit (v2)** | **6/6 (100.0%)** | **6/6 (100.0%)** | — | — | `--no-force-compact`; 1 Codex `rate_limited` stop on slot 3 cleanly recovered via `--resume`. |
| **SWE-bench aligned (v2)** | **2/10 (20.0%)** | **2/10 (20.0%)** | **8/10 (80.0%)** | **7/10 (70.0%)** | `xarray-6938` passed upstream 4/4 after prompt alignment; `xarray-6992 rep=2 codex` timed out at 300s (Pi passed public contract). |
| *Maintenance (v1 ref)* | *4/4 (100.0%)* | *4/4 (100.0%)* | — | — | Single-turn verified baseline from `cbc5269`. |
| *Terminal-Bench (v1 ref)* | *4/4 (100.0%)* | *4/4 (100.0%)* | — | — | Single-turn verified baseline from `cbc5269`. |

\* **Medium-Dev `scope_violation` note**: `eval/medium_dev.json` intentionally omitted explicit `"Modify only ..."` file lists from prompts, while `eval/run.py`'s `within_scope()` rejects any extra test/helper file left in the workspace. Both CLIs achieved `8/8` visible self-check markers (`python3 check.py`) and `0` edit errors, but Pi left extra local verification/helper files in all 8 trials whereas Codex stayed within the 4 existing files on 6/8 trials. Treat this as a workspace-hygiene / strict-scope difference rather than a confirmed logic defect.

### SWE-bench Aligned (v2) Per-Task Breakdown

| Task ID | Pi Upstream | Codex Upstream | Pi Public Contract | Codex Public Contract |
|---|---:|---:|---:|---:|
| `pytest-dev__pytest-10356` | 0/2 | 0/2 | 0/2 | 0/2 |
| `pylint-dev__pylint-8898` | 0/2 | 0/2 | 2/2 | 2/2 |
| `pydata__xarray-6992` | 0/2 | 0/2 (1 timeout) | 2/2 | 1/2 (1 timeout) |
| `pydata__xarray-6938` | **2/2** | **2/2** | 2/2 | 2/2 |
| `pydata__xarray-7229` | 0/2 | 0/2 | 2/2 | 2/2 |
| **Total** | **2/10** | **2/10** | **8/10** | **7/10** |

---

## 2. Timing & Rate-Limit Resilience

| Track | Arm | Active Median / P90 (s) | Wall Median / P90 (s) | Wall Total (s) | Backoff (s) | Rate-Limited Stops |
|---|---|---:|---:|---:|---:|---:|
| Medium-Dev (v2) | Pi | 110.2 / 127.5 | 110.3 / 127.7 | 895.6 | 0.0 | 0 |
| Medium-Dev (v2) | Codex | 108.6 / 211.2 | 108.8 / 211.3 | 989.7 | 0.0 | 0 |
| Resume-after-edit (v2) | Pi | **66.3 / 122.4** | 66.5 / 122.6 | 440.9 | 0.0 | 0 |
| Resume-after-edit (v2) | Codex | 102.1 / 258.8 | 102.5 / 258.9 | 752.7 | 0.0 | 1 (resumed cleanly via `--resume`) |
| SWE-bench aligned (v2) | Pi | **138.7 / 230.2** | 138.9 / 230.4 | 1,507.8 | 0.0 | 0 |
| SWE-bench aligned (v2) | Codex | 142.3 / 206.7 | 150.3 / 207.4 | 1,486.1 | 0.0 | 0 (1 × 300s timeout) |
| **v2 3-Track Total (48 trials)** | **Pi** | **108.0 / 191.6** | — | **2,844.3** | **0.0** | **0** |
| **v2 3-Track Total (48 trials)** | **Codex** | **122.6 / 206.7** | — | **3,228.5** | **0.0** | **1** |

---

## 3. Tokens & API-Equivalent Cost

API-equivalent cost uses `gpt-6.2-sol` Standard pricing (**Input `$2.00/1M`**, **Cache Read `$0.10/1M`**, **Output `$10.00/1M`**). This is an analytical cost model, not a ChatGPT Plus subscription quota measurement.

| Track | Arm | Input | Cache Read | Output | Total Tokens | Cache Hit | API-Eq Cost | Cost / Solve |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Medium-Dev (v2) | Pi | 106,847 | 273,664 | 34,527 | 415,038 | 71.9% | **$0.5863** | —\* |
| Medium-Dev (v2) | Codex | 102,708 | 1,068,800 | 45,055 | 1,216,563 | 91.2% | $0.7628 | $0.1271 |
| Resume-after-edit (v2) | Pi | 89,485 | 237,056 | 11,503 | 338,044 | 72.6% | **$0.3177** | **$0.0530** |
| Resume-after-edit (v2) | Codex | 110,022 | 1,597,696 | 15,862 | 1,723,580 | 93.6% | $0.5384 | $0.0897 |
| SWE-bench aligned (v2) | Pi | 321,107 | 2,952,960 | 45,766 | 3,319,833 | 90.2% | **$1.3952** | $0.6976 (up) / **$0.1744 (pc)** |
| SWE-bench aligned (v2) | Codex† | 288,276 | 4,572,288 | 44,451 | 4,905,015 | 94.1% | $1.4783 | $0.7392 (up) / $0.2112 (pc) |
| **v2 3-Track Total (48 trials)** | **Pi** | **517,439** | **3,463,680** | **91,796** | **4,072,915** | **87.0%** | **$2.2992** | **$0.2874 (up) / $0.1642 (pc)** |
| **v2 3-Track Total (48 trials)** | **Codex†** | **501,006** | **7,238,784** | **105,368** | **7,845,158** | **93.5%** | **$2.7796** | **$0.1985 (up) / $0.1463 (pc)** |
| *Maintenance (v1 ref)* | *Pi / Codex* | *29,814 / 41,051* | *22,528 / 351,104* | *4,237 / 5,853* | *56,579 / 398,008* | *43.0% / 89.5%* | *$0.1043 / $0.1757* | *$0.0261 / $0.0439* |
| *Terminal-Bench (v1 ref)* | *Pi / Codex* | *15,014 / 24,495* | *9,216 / 299,648* | *3,325 / 7,982* | *27,555 / 332,125* | *38.0% / 92.4%* | *$0.0642 / $0.1588* | *$0.0161 / $0.0397* |
| **Combined 5-Track (64 trials)** | **Pi** | **562,267** | **3,495,424** | **99,358** | **4,157,049** | **86.1%** | **$2.4677** | **$0.1542 (up) / $0.1122 (pc)** |
| **Combined 5-Track (64 trials)** | **Codex†** | **566,552** | **7,889,536** | **119,203** | **8,575,291** | **93.3%** | **$3.1141** | **$0.1415 (up) / $0.1153 (pc)** |

† Codex SWE-bench tokens cover 9 completed trials; the 10th (`xarray-6992 rep=2 codex`) timed out at 300s without a `turn.completed` usage record.

**Key validation of Task 4 fix**: Removing Codex's 5-turn cumulative double-counting reduced `Resume-after-edit` Codex tokens from `5,114,368` (`$1.458`) in v1 to **`1,723,580` (`$0.5384`)** — a **2.97× reduction** matching our ~3× analytical estimate. Even after the fix, stock Pi remained **41% cheaper** on `Resume-after-edit` (`$0.3177` vs `$0.5384`), **17.3% cheaper** across v2 (`$2.30` vs `$2.78`), and **20.8% cheaper** across all 5 combined tracks (`$2.47` vs `$3.11`), while using **~50% fewer total tokens**.

---

## 4. Separated Tool Error Taxonomy (v2 Tracks)

| Track | Arm | Tool Calls | Total Tool Errors | Shell Non-Zero Exits | Non-Shell Tool Errors | Edit Errors | Tool Error Rate |
|---|---|---:|---:|---:|---:|---:|---:|
| Medium-Dev (v2) | Pi | 124 | 12 | 12 | 0 | 0 | 9.7% |
| Medium-Dev (v2) | Codex | 83 | 13 | 13 | 0 | 0 | 15.7% |
| Resume-after-edit (v2) | Pi | 97 | 5 | 5 | 0 | 0 | 5.2% |
| Resume-after-edit (v2) | Codex | 83 | 10 | 10 | 0 | 0 | 12.0% |
| SWE-bench aligned (v2) | Pi | 338 | 40 | 38 | 2 | 2 | 11.8% |
| SWE-bench aligned (v2) | Codex | 232 | 54 | 54 | 0 | 0 | 23.3% |
| **v2 3-Track Total** | **Pi** | **559** | **57** | **55** | **2** | **2** | **10.2%** |
| **v2 3-Track Total** | **Codex** | **398** | **77** | **77** | **0** | **0** | **19.3%** |

100% of Codex's 77 tool errors and 96.5% of Pi's 57 tool errors were **exploratory shell non-zero exits** (e.g., `rg` no-match or failing repro `pytest`), with only 2 actual non-shell/edit errors across all 48 v2 trials (both in Pi on SWE-bench).

---

## 5. Artifacts & Cleanup

- Local raw JSONLs & verified submissions (git-ignored): `.reins/v2/pi-vs-codex-v2/{medium-dev.jsonl,resume-after-edit.jsonl,swebench.jsonl,swebench-graded.jsonl,swebench-submissions/}`.
- Original `.reins/v2/pi-vs-codex/` and all holdout splits were not modified.
- Both Pi (`not_ready`) and Codex (`Not logged in`) were logged out, and `reins-pilot-runner-1`, `reins-pilot-egress-1`, and both Docker networks were removed.
