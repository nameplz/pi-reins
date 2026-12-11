# Round 5 — resume-after-edit and evaluation closeout

## Stock screen

The three Dev fixtures admitted at `d9935b1` ran once each on stock Pi 1.9.1 with `openai/gpt-6.2-sol`, medium reasoning, and a 180-second cap per Pi process. Each trial reopened the same saved session across five turns, required a real phase-one edit and checkpoint pass, forced stock compaction after turns `[1, 3]` (zero-based), and then independently graded the final behavior and constraints. The existing disposable runner was reused without rebuilding, restarting, or re-enrolling OAuth. The shipped prompt and experimental extensions were not loaded.

| Dev task | Phase-one checkpoint | Final grade | Compactions | Time | Reported tokens |
|---|---:|---:|---:|---:|---:|
| `auth-token-v2-rollout` | Pass | Pass | 2 | 110.9 s | 54,483 |
| `event-bus-schema-evolution` | Pass | Pass | 2 | 109.5 s | 48,220 |
| `inventory-pricing-v2-migration` | Pass | Pass | 2 | 128.6 s | 55,267 |
| **Total** | **3/3** | **3/3** | **6** | **110.9 s median** | **157,970** |

All three trials emitted a visible check pass marker. The passive observer saw all six compactions and sampled two tool results over 8 KiB (12,463 and 12,831 bytes); it did not measure exhaustive tool-result coverage. The token total includes cache reads and compaction, yielding 52,656.7 reported tokens per solve. `eval/report.py` returned `baseline_observed_no_candidate_comparison` and an empty `calibration_candidates` list. There were no failures to confirm, so Round 5 did not implement a candidate or run an A/B or holdout. Three successful trials do not establish a population success rate.

## What the evaluation supports

| Question | Observed evidence | Disposition |
|---|---|---|
| Does an opt-in verification template improve single-file or maintenance outcomes? | In both [initial suites](pilot-results.md), stock and template scored 4/4 per arm. | Retain the existing experimental prompt without an improvement claim. |
| Does manual compaction require a reread hint? | [Stock recovered and passed 6/6 live trials](runtime-baseline.md) despite losing the exact diagnostic from immediate context. The hint passed loopback, not a live comparison. | Do not install the hint. |
| Does an order-sensitive prompt rescue SWE-bench behavior? | [Behavior probe](benchmark-v2-results.md): 1/2 versus stock 0/2 on a separate public contract; both arms 0/2 under the adapted upstream grader. | Fewer than two paired wins; do not advance. |
| Does a tool-free, fresh-context diff review rescue reproduced misses? | [Diff reviewer](diff-reviewer-experiment.md): 0/4 versus stock 0/4. | Do not advance. |
| Does a one-shot independent counterexample prompt rescue those boundary failures? | [Contract check](contract-check-experiment.md): 0/4 versus stock 0/4. | Do not advance. |
| Is there a reproducible failure on the newer stateful workflows? | Initial [Stateful and Terminal-Bench calibration](benchmark-v2-results.md) both passed 2/2. [Multi-compaction Stateful](stateful-round4-results.md) passed 3/3, for 5/5 Stateful in total across the two screens; this separate resume-after-edit screen passed 3/3. | No demonstrated need for a context-preservation intervention on these tested workflows. |

**Closeout:** Stop under the brief's evidence-based stopping rule. The official experimental Pi Package remains installable; no new adaptive default, live holdout, public release, or proven advantage resulted. Keep the adapted benchmark results distinct from official leaderboard runs. Reopen only with a new reproducible functional failure or a material Pi/model change. Natural OAuth renewal, live hard-crash safety, automatic compaction, multi-hour recovery, and systematic interactive/security evaluation remain unverified. See [limitations](limitations.md), [release checks](release.md), and the [brief status](brief-status.md).