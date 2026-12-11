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

## Execution status

The offline replay finished and all 34 unit tests, Pi smoke, and runtime smoke passed. The disposable runner reported `not_ready` after setup; the preceding round had already logged out. No interactive login was completed for Round 3. Zero live requests, verdicts, or wins were observed; this is **not evaluated**, not a failed Dev gate. The signed-out runner and its networks were removed. No holdout or release change.

To resume, rebuild `eval/docker/compose.yml`, start the disposable stack, and stage only the two matched public archives from `.reins/v2/round2/archives/` and the filtered manifest and evidence from `.reins/v2/round3/paired/`. Obtain a fresh interactive login in the runner (`pi auth login openai --no-browser`) and verify with `pi auth check --provider openai --no-refresh`. Use `eval/run.py --suite swebench --candidate contract_check --split dev --repeats 2 --seconds 300` with the matched evidence and pinned model, then export the checked submissions for `eval/grade_external_batch.py` and `eval/report.py` outside the OAuth runner. Keep private grading data and credentials separate.
