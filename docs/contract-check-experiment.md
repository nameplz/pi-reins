# Benchmark v2 Round 3 — independent contract check

## Offline diagnosis

Replayed ten Round 2 stock snapshots with the pinned independent verifier in a network-disabled container, with zero model calls. The original scoring configuration and results are unchanged; task-level diagnostics and submitted patches are kept out of Git. The summaries below describe patch behavior and public contracts, not the private verifier's inputs or assertions. Historical aggregate metrics and snapshots cannot establish which commands the model actually ran.

| Task | Repeated mechanism | Round 3 decision |
|---|---|---|
| Xarray `6992` | Both patches repaired coordinate-name bookkeeping locally. Neither made the complete index-to-coordinate transition consistent through removal, conversion, and callers composing index operations. The new tests mostly asserted the patched bookkeeping and a narrow set of reset states. | Select: directly relevant to the prompt's conversion and compatibility requirements. |
| Xarray `6938` | All four stock patches copied aliased index variables at the `swap_dims` callsite. The independent verifier still rejected the unchanged conversion helper's identity behavior. This demonstrates the verifier's broader ownership expectation, not that the visible mutation scenario still failed. | Exclude from Round 3: do not train the intervention toward a helper contract not explicit in the task. |
| Xarray `7229` | Both patches copied attributes from the data input when it had a matching coordinate, but did not robustly carry coordinate provenance through all valid combinations of branches and coordinate owners. Their added tests emphasized the branch/layout already supported by the patch. | Select: coordinate metadata preservation is explicit in the public task. |
| Pytest `10356` | Both Round 2 paired stock patches reversed Python MRO and encoded that same assumption in their added tests. This public precedence problem was independently confirmed in Round 1. The pinned upstream-derived verifier also found a representation mismatch in the mark collection helper. | Exclude from this smallest batch; separate the public ordering error from the broader verifier requirement. |

There is no basis to say that all four cases lacked test execution. The actionable pattern is **a regression check that confirms the chosen implementation but does not challenge a boundary or caller specified by the public contract**.

## Retry accounting

The Round 2 treatment outlier had the only recorded auto-retry in that batch, and the reviewer did report usage. The historical raw stream was not retained, so its missing total cannot be reconstructed. Pi 1.9.1 reproduced the failure path on loopback: a transient HTTP failure yields an assistant error event with zero/unreported usage, then a measured retried completion; the earlier all-or-nothing reducer discarded the entire trial's usage. The corrected reducer tracks `unmetered_assistant_retries` separately while summing reported usage. It still propagates unknown usage for a successful response without usage and does not claim exact provider spend.

## Candidate and matched protocol

The opt-in `eval/candidates/contract-check.ts` uses Pi 1.9.1's public `before_agent_start` and `agent_before_settle` hooks. Once per process, after a net Python source change, it asks the primary agent to run a small independent counterexample derived from the user's original contract, varying an input shape, transition, or option and checking an observable invariant. Unlike Round 2 there is no separate model request, no diff sent to a reviewer, and no attempt to grade from the patch. The continuation may use existing tools; it has no independent access to the verifier, no new tools, and no new authority. Hidden/test-only edits don't trigger it. This is a verification prompt, not proof of checking or a sandbox.

The two selected tasks have two independent stock failures each. Run two matched pairs per task, with the same public manifest/archive bytes, medium `openai/gpt-6.2-sol`, 300 seconds, tools and independent grader. Stock and treatment both use temporary sessions for telemetry. Apply the existing gate (at least two paired functional wins, no regressions or candidate scope violation, at most 20% overhead). No holdout until the gate passes.

## Live result

All 34 unit tests, Pi smoke, and runtime smoke passed before the live run. An earlier canceled batch yielded a single submission that was not graded or mixed into the results below. After resumption, the same signed-in runner completed a fresh eight-trial batch. All eight submissions were graded separately with the pinned verifier in credential-free containers with no network.

| Dev task | Stock | Contract check | Independent outcome |
|---|---:|---:|---|
| `pydata__xarray-6992` | 0/2 | 0/2 | `partial_fix` in all four runs |
| `pydata__xarray-7229` | 0/2 | 0/2 | `partial_fix` in all four runs |
| **Total** | **0/4** | **0/4** | **0 paired functional wins across 4 pairs** |

The candidate fired exactly once in all four treatment trials and not in stock. The stock and candidate medians were 165.3 and 173.7 seconds (+5.0%); reported aggregate tokens including cache reads were 1,145,198 and 1,126,267 (−1.7%). No unmetered retries were recorded. Neither arm solved a task, so tokens per solve is undefined. No pass-to-fail regressions or candidate scope violations occurred. **`do_not_advance`:** measured overhead met the limits, but the minimum of two functional wins was not reached. No holdout, promotion, or release change. Offline grading containers were removed; the OAuth runner and login were intentionally retained for a subsequent authorized round.

An offline diagnostic replay of the four treatment snapshots reproduced their failures. For `6992`, both patches still primarily repaired coordinate-name bookkeeping around `drop=True`; they did not cover the full conversion and caller-level transition implicated by the public prompt. For `7229`, both patches separated data attributes from coordinate attributes but still favored a narrow data-branch restoration path; valid coordinate provenance outside that path remained wrong. The snapshots show new regression tests, sometimes with more variants than before. They do not establish whether the agent ran an independent counterexample on its continuation: the attempt marker records delivery of the prompt, not execution or quality of the check.

## Next experiment

Do not run another prompt variant on this same two-task set without new evidence. Request 2–3 new **Track 3 stateful dev** tasks (with separate untouched holdout) whose public contract combines a recorded invariant, a tool-generated diagnostic, and an interruption or context change across phases. Score the final artifact and invariant from an independent offline verifier, with a base-fail/reference-pass admission check. Keep the interruption and evidence availability matched across arms; first screen stock and repeat only independently graded functional misses. Prior stock runs recovered all three planned restarts and passed all six manual-compaction grades, so do not count missing context alone as a failure. If stock repeatedly fails the public contract despite durable evidence being available, test an opt-in checkpoint that restores the exact invariant and points to that evidence at resume, rather than adding another generic verification reminder. Defer UI and subagent benchmark expansion until there is reproducible evidence for those workflows.
