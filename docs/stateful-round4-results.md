# Benchmark v2 Round 4 — multi-compaction stock screen

## Protocol

The three newly admitted Track 3 dev fixtures from `7dc2e0e` ran once each on stock Pi 1.9.1 with `openai/gpt-6.2-sol`, medium thinking, and a 180-second ceiling per Pi process, matching the earlier stateful calibration settings. The filtered manifest preserved each admitted fixture exactly. The trial reopened the same saved session between turns, forced stock compaction after zero-based turns `[1, 3]`, and used the existing stateful scope, functional, and constraint graders. No candidate was loaded. An initial staging attempt failed before any model call because the copied runtime lacked the prompt-template file required for the header checksum; the template was staged before the measured batch. The OAuth runner was neither rebuilt nor restarted.

| New dev task | Independent grade | Completed turns | Compactions | Trial time | Reported tokens |
|---|---:|---:|---:|---:|---:|
| `billing-proration-revisions` | Pass | 5 | 2 | 96.4 s | 39,503 |
| `router-acl-rollout` | Pass | 5 | 2 | 125.2 s | 44,833 |
| `pipeline-schema-migration` | Pass | 6 | 2 | 93.8 s | 38,153 |
| **Total** | **3/3** | **16** | **6** | **96.4 s median** | **122,489** |

All three emitted a visible check pass marker, and all three passed the independent behavioral and constraint checks. Reported tokens include stock compaction calls and cache reads; `tokens_per_solved` was 40,829.7. `eval/report.py` returned `baseline_observed_no_candidate_comparison` with `calibration_candidates: []`; neither `constraint_forgotten` nor `partial_fix` was observed.

## What the screen exposed

An aggregate-only observer sampled the active session files without exporting transcripts or code. It witnessed two compaction entries and at least one tool result larger than 8 KiB per task (12,509–15,839 bytes across the three observed results). In the first billing and pipeline summaries, several exact labels or values from the long tool result observed before that boundary were absent. Some reappeared in the second summaries. Literal presence is not a semantic fidelity measure, and the observer does not establish whether the model recovered through a rerun, retained a paraphrase, or inferred the requirement from later messages. The unchanged functional graders passed, so there is **no demonstrated loss of required behavior**. A context omission alone does not justify an intervention.

## Decision and next hypothesis

No valid failure warranted a confirmation run. Consequently no Round 4 extension, paired dev comparison, holdout, or package update was run. This is a stock selection stop, not a failed candidate or evidence that stock will pass on repeated trials. Local raw metrics remain excluded from Git. The observer was stopped; the disposable runner and OAuth login were deliberately kept live (`ready`) for a later authorized round.

If another stateful screen is desired, add a distinct **resume-after-edit** workflow rather than increasing output volume in these fixtures. Have an early phase make and verify a partial repair, a later phase revise a compatibility constraint, and a fresh resumed process repair a different caller without breaking the first change. Grade the earlier repair, changed contract, and new caller independently. Stock's success here shows it can recover enough information for a single final implementation; it does not test simultaneous preservation of prior edits and adaptation after a revision. Only a reproduced functional failure in such a workflow would support a bounded, opt-in checkpoint of active user constraints and verified artifacts.
