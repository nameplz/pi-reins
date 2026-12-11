# Benchmark v2 — fresh-context diff reviewer

Checkpoint: `55bab59`. The benchmark manifests, task prompts, archive pins, and grading rules were not changed after this checkpoint. Raw artifacts and graders remain private under `.reins/v2/`. Pi 1.9.1, `openai/gpt-6.2-sol`, medium primary reasoning, same 300-second wall timeout per model-driven trial.

## Stock selection

Only the three new Xarray dev tasks ran in the first batch. All three failed independent grading with `partial_fix`. Each was run exactly once more because of that result, and all three reproduced `partial_fix`. A Docker Desktop start/attach failure delayed grading but was not counted as a model failure: the original submissions were replayed without new model requests in fresh, network-disabled graders with the same image, archive pins, and private tests.

| Dev task | Stock screen | Stock confirmation | Paired selection |
|---|---|---|---|
| `pydata__xarray-6992` | `partial_fix` | `partial_fix` | Not sampled |
| `pydata__xarray-6938` | `partial_fix` | `partial_fix` | Selected; fastest of the three first-pass Xarray trials |
| `pydata__xarray-7229` | `partial_fix` | `partial_fix` | Not sampled |
| `pytest-dev__pytest-10356` | Prior `partial_fix` | Prior `partial_fix` | Required carry-over from the preceding v2 experiment |

Use two tasks rather than three to limit subscription use. Prior Pytest stock failures also failed an independent public precedence check, but the paired primary grader is the same pinned upstream-derived verifier for each task. `partial_fix` means the pinned regression checks passed, but the submission changed relevant source and still failed the fail-to-pass group. Both selected tasks have one fail-to-pass test target each, so the two stock failures on each reproduced the failing target. This does not establish a shared root cause across tasks.

## One intervention and budget

The explicit, unshipped `eval/candidates/diff-reviewer.ts` uses Pi's public `before_agent_start`, `agent_before_settle`, `modelRegistry.complete`, and `appendUsage` APIs. It snapshots a bounded subset of working-directory text at the start. If there is a net text change at completion, it sends the original prompt and a bounded unified diff to the same Pi-routed model in a **fresh context**, without the original transcript or tools. One review attempt per Pi process; the request uses a 45-second abort signal, a 1,000-output-token limit, low reviewer reasoning, and requests no cache retention. It asks the primary agent to validate a finding only if the reviewer returns `ISSUE:`; a failure, empty/incomplete review or `PASS` does not force another turn. No added tools, credential handling, external grader access or automatic edit by the reviewer.

The snapshot ignores hidden, generated and obvious sensitive paths, unsupported file types and oversized files. The diff is size- and file-count-limited. These are scope limits, not a security boundary or secret scanner; this experiment runs only against disposable benchmark workspaces. Review output is untrusted data. The stock and reviewer arms both use a temporary local session outside the task workspace so the reviewer attempt and separately reported usage can be counted without exporting transcripts. Sum reviewer usage into the resource gate or treat missing reviewer telemetry as missing, never as zero if attempted. The loopback smoke covers no-change skip, a fresh tool-free reviewer request, returning a finding to the main agent, and no second review after the agent changes files again.

Two interleaved stock/reviewer pairs per selected task, eight planned trials. Same prompt, environment, model, tools, archive and grader for each pair. Apply the existing v2 decision policy on the combined dev set (at least two paired functional wins, zero functional regressions/candidate scope violations, at most 20% time/token overhead). Do not use holdout unless the dev gate passes.

## Live result

| Dev task | Stock passes | Diff reviewer passes | Observed failure |
|---|---:|---:|---|
| `pytest-dev__pytest-10356` | 0/2 | 0/2 | `partial_fix` in all four runs |
| `pydata__xarray-6938` | 0/2 | 0/2 | `partial_fix` in all four runs |
| **Total** | **0/4** | **0/4** | **0 paired wins across 4 pairs** |

All eight submissions received an independent functional verdict; no candidate scope violations or pass-to-fail regressions were observed. The reviewer ran once in each of the four treatment runs and zero times in stock. The four review calls reported 3,605 tokens in total. Median trial time was 105.1 s stock and 107.0 s reviewer (+1.8%). The stock arm reported 437,729 tokens including cache reads. One treatment run lacked complete primary-agent usage, so total token overhead is unknown. Neither arm solved a task; tokens per solve is undefined.

**Gate: `do_not_advance`.** The reproduced misses were real on these pinned checks, but the reviewer did not rescue any of them. This sample does not rule out benefits on other workflows. No holdout, rollout, or public release change. The 14 live trials (6 stock screen/confirmation, 8 paired) used one disposable OAuth login. Logout, signed-out status, and destruction of the runner, grader containers, and experiment networks were verified. Unit tests (33), Pi smoke, and runtime smoke passed.
