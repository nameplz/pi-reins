# Benchmark v2 — stock screening and gated experiment

This page records the first v2 round. Follow-ups: [Xarray stock expansion and diff reviewer](diff-reviewer-experiment.md), [independent contract check](contract-check-experiment.md), and [multi-compaction stateful stock screen](stateful-round4-results.md).

## Stock calibration

Pi 1.9.1, `openai/gpt-6.2-sol`, medium reasoning, one dev repeat per task. Track 3 is a previous separate authenticated batch. Track 1 and 2 ran through a public-only runner and a distinct credential-free grader. Token figures are Pi-reported totals, including cache reads and, for Track 3, the summary requests; they do not estimate subscription burn.

| Track | Independent passes | `calibration_candidates` | `failure_categories` | `tokens_per_solved` |
|---|---:|---|---|---:|
| Stateful | 2/2 | none | none | 18,930 |
| SWE-bench adapted, pinned upstream test selections | 0/2 | `pytest-dev__pytest-10356`, `pylint-dev__pylint-8898` | `partial_fix`: 2 | unavailable (no solves) |
| Terminal-Bench adapted | 2/2 | none | none | 8,754 |

Track 1's first grading attempt rejected both submissions for changing project test files. Inspection found normal test edits alongside source edits. A correction restored the pinned tests **only in the grading copy**, then applied the same hidden tests to the same source outputs. No second model run was used for that correction. The original and corrected judgments are preserved locally. This is not the removal of a true failure: both source outputs still failed the pinned upstream test selection.

## Confirmed failure and diagnostic qualification

A second stock-only batch on both Track 1 tasks reproduced `partial_fix` under the adapted upstream verifier. A separately authored public-contract probe, first checked against both the base and reference, distinguished the mechanisms:

- **Pytest:** both stock patches reverse the Python MRO before publishing inherited marks. Both fail a public check for which marker wins, not merely an internal return-type assertion. This meets the reproduction gate and supports a narrowly scoped precedence-verification hypothesis.
- **Pylint:** both stock patches pass the observed user contract for valid comma-bearing regexes through CLI and config-file paths. The pinned upstream grade also checks details of the diagnostic for a malformed regex. The broader score is preserved, but that diagnostic was not part of the sanitized prompt and is not used to select a harness intervention.

## Paired dev protocol (one intervention)

Use only the confirmed Pytest dev task and the previously defined independent public-contract probe as the primary outcome. Keep the adapted upstream test selection as a secondary outcome. Two pairs; order alternates across repeats. Freeze prompt, archive, model, reasoning, tools, 300-second ceiling, and grader between arms. The only intervention is the explicitly loaded `eval/candidates/behavior-probe.ts`. It uses the public Pi `before_agent_start` system-prompt-sections API (the same mechanism as Pi's `prompt-customizer.ts` example). On language about precedence or ordering it requests a targeted public-behavior check; it does not state the expected order, read fixture/grade files, alter tools, run tools, or force more turns. The real Pi loopback smoke verified activation and its absence on an unrelated prompt.

Advance to holdout only for two paired functional wins, zero regressions or candidate scope violations, and no more than 20% median time or aggregate reported-token overhead. A public-contract miss or high overhead is a reason to stop, not to alter rubrics or use more quota on the same candidate. No default release resource is changed.

## Paired dev result and closeout

| Arm | Primary: public-contract passes | Secondary: adapted upstream passes | Median time | Total Pi-reported tokens |
|---|---:|---:|---:|---:|
| Stock | 0/2 | 0/2 | 107.07 s | 202,996 |
| Behavior probe | 1/2 | 0/2 | 95.92 s | 190,434 |

The candidate won the first pair by the public-contract grader; neither arm passed the second pair. There were zero paired regressions and zero candidate scope violations. The candidate's lower aggregate tokens and median time (−6.2% and −10.4%) are descriptive observations on two pairs, not efficiency or cost improvements. Neither grader met the two-win gate. Both reports returned **`do_not_advance`**: no live holdout, default enablement, or publication of the candidate. The experiment demonstrates a repeatable stock failure and one successful intervention trial, not a reproducible improvement.

Total authenticated v2 trials: six stock calibration, two stock confirmations, four matched dev runs. `.reins/stateful-cal.jsonl` and `.reins/v2/{live,confirm,paired}/` contain local measurements and grading records; no transcripts, hidden verifiers, or credentials were published. Verified logout and removed the Docker runner and networks. The public `v0.1.0` remains unchanged.
