# Stock Pi vs. stock Codex CLI — paired Dev comparison

## Protocol

Comparison infrastructure: `bb76403`. Stock Pi 1.9.1 and stock Codex CLI 0.174.0 used the same requested model (`gpt-6.2-sol`) and medium reasoning over their official ChatGPT sign-ins. This compares complete harnesses, not just model quality or a Pi Reins extension. The two harnesses retain their native prompts, tools, and provider transports; identical model identifiers do not prove identical server-side routing.

The four Dev tracks were run in order: `maintenance`, `resume-after-edit`, adapted Terminal-Bench, and adapted SWE-bench. Two repeats per task with alternating arm order, a 300-second limit per CLI invocation, and fresh workspaces. The resume-after-edit track retained each arm's native session and disabled evaluator-forced compaction for both. The non-root OAuth runner had no host mounts or published ports, used the configured allowlisted egress, and did not receive the external private graders. Terminal-Bench and SWE-bench used pinned public archives, integrity-checked submissions, and an independently run credential-free grader with no network or mounts. These are curated Dev fixtures, not official leaderboard scores.

Wall time measures the final recorded harness attempt and does not include between-attempt waits or external grading. Active time is the observed JSONL event interval, excluding backoff identified by the runner's parser. Startup, cleanup, or unclassified waits can make wall and active times differ. P90 is nearest rank (at these sample sizes often the maximum). Reported retries and waits outside trials are listed separately; omitted usage is not estimated. Normalized token input excludes cache reads, `total` includes cache reads, and `cache_hit_ratio = cache_read / (input + cache_read)`. Tokens per solve divide all scored reported tokens in that arm by its number of passes, not just tokens on successful runs; these counters are not a bill or subscription usage estimate.

## SWE-bench interruption and recovery

The ninth planned SWE-bench attempt (Xarray `7229`, Pi, repeat 1) completed at the CLI with exit 0 but returned `submission_invalid` while packaging its workspace. The non-root runner's 128 MiB `/tmp` showed 118 MiB used and 11 MiB available after the halt, making temporary-storage exhaustion a plausible cause, not a proven exception: the exporter did not retain the exception class or errno. This infrastructure attempt was not a functional loss or a rate-limit event. It consumed 161.5 wall seconds and reported 269,165 tokens, separately from the scored comparison below.

The first eight valid snapshots and their independently graded rows were retained. Their runner copies were removed only after local and remote SHA-256 verification, reducing `/tmp` occupancy to 67 MiB. A local recovery driver selected the original plan's exact suffix, beginning with a fresh attempt at the invalid slot. It used the unchanged pinned harness, model, archives, grade rules, arm order and timeout. After each completed trial, the snapshot was exported, verified and removed before starting the next; that handoff is outside the recorded trial time. The final SWE-bench report joins the first eight preserved rows with the twelve recovery rows and validates both headers, slot sequence, and hashes. Future infrastructure should record a sanitized pack stage, exception category/errno, and workspace/archive limits or capacity counters; use a bounded per-artifact transfer and a first-class resumable plan, rather than silently classifying all packaging failures alike.

## Functional outcomes

| Track | Pi passes | Codex passes | Pi win / loss / tie | Ties: both pass / both fail |
| --- | --- | --- | --- | --- |
| Maintenance | 4/4 (100.0%) | 4/4 (100.0%) | 0 / 0 / 4 | 4 / 0 |
| Resume-after-edit | 6/6 (100.0%) | 6/6 (100.0%) | 0 / 0 / 6 | 6 / 0 |
| Terminal-Bench adapted | 4/4 (100.0%) | 4/4 (100.0%) | 0 / 0 / 4 | 4 / 0 |
| SWE-bench adapted | 0/10 (0.0%) | 0/10 (0.0%) | 0 / 0 / 10 | 0 / 10 |
| Overall | 14/24 (58.3%) | 14/24 (58.3%) | 0 / 0 / 24 | 14 / 10 |

Paired wins and losses are from Pi’s perspective, comparing independently graded outcomes for the same task and repeat. Both pass and both fail count as ties.

| Track | Pi failure categories | Codex failure categories |
| --- | --- | --- |
| Maintenance | None | None |
| Resume-after-edit | None | None |
| Terminal-Bench adapted | None | None |
| SWE-bench adapted | `partial_fix` 10 | `partial_fix` 10 |
| Overall | `partial_fix` 10 | `partial_fix` 10 |

## Timing and rate limits

| Track | Arm | Active median / P90 (s) | Wall median / P90 (s) | Wall total (s) | In-trial backoff total (s) | Outside-trial backoff (s) | Rate-limited attempts: retried / terminal |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Maintenance | Pi | 31.9 / 38.2 | 32.0 / 38.3 | 125.3 | 0.0 | 0.0 | 0 / 0 |
| Maintenance | Codex | 36.5 / 49.9 | 37.0 / 49.9 | 154.7 | 0.0 | 0.0 | 0 / 0 |
| Resume-after-edit | Pi | 59.0 / 67.5 | 59.2 / 67.6 | 358.9 | 0.0 | 0.0 | 0 / 0 |
| Resume-after-edit | Codex | 78.1 / 101.3 | 78.2 / 101.4 | 490.3 | 0.0 | 0.0 | 0 / 0 |
| Terminal-Bench adapted | Pi | 22.9 / 23.9 | 23.0 / 24.0 | 92.4 | 0.0 | 0.0 | 0 / 0 |
| Terminal-Bench adapted | Codex | 51.1 / 57.6 | 51.2 / 57.7 | 204.1 | 0.0 | 0.0 | 0 / 0 |
| SWE-bench adapted | Pi | 122.0 / 147.3 | 122.4 / 147.5 | 1176.2 | 0.0 | 0.0 | 0 / 0 |
| SWE-bench adapted | Codex | 96.6 / 156.4 | 96.9 / 156.6 | 1067.1 | 0.0 | 0.0 | 0 / 0 |
| Overall | Pi | 61.0 / 144.7 | 61.2 / 144.9 | 1752.8 | 0.0 | 0.0 | 0 / 0 |
| Overall | Codex | 76.3 / 151.1 | 76.4 / 151.2 | 1916.2 | 0.0 | 0.0 | 0 / 0 |

## Reported tokens

| Track | Arm | Input | Cache read | Output | Total | Cache hit ratio | Tokens per solve |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Maintenance | Pi | 29,814 | 22,528 | 4,237 | 56,579 | 43.0% | 14,144.8 |
| Maintenance | Codex | 41,051 | 351,104 | 5,853 | 398,008 | 89.5% | 99,502.0 |
| Resume-after-edit | Pi | 100,138 | 274,688 | 11,012 | 385,838 | 73.3% | 64,306.3 |
| Resume-after-edit | Codex | 297,460 | 4,778,368 | 38,540 | 5,114,368 | 94.1% | 852,394.7 |
| Terminal-Bench adapted | Pi | 15,014 | 9,216 | 3,325 | 27,555 | 38.0% | 6,888.8 |
| Terminal-Bench adapted | Codex | 24,495 | 299,648 | 7,982 | 332,125 | 92.4% | 83,031.2 |
| SWE-bench adapted | Pi | 291,619 | 1,551,616 | 33,568 | 1,876,803 | 84.2% | — |
| SWE-bench adapted | Codex | 305,776 | 4,094,080 | 40,873 | 4,440,729 | 93.0% | — |
| Overall | Pi | 436,585 | 1,858,048 | 52,142 | 2,346,775 | 81.0% | 167,626.8 |
| Overall | Codex | 668,782 | 9,523,200 | 93,248 | 10,285,230 | 93.4% | 734,659.3 |

## Tools and visible checks

| Track | Arm | Tool calls | Tool errors | Tool error rate | Edit errors | Self-check pass marker |
| --- | --- | --- | --- | --- | --- | --- |
| Maintenance | Pi | 34 | 4 | 11.8% | 0 | 4/4 |
| Maintenance | Codex | 33 | 3 | 9.1% | 0 | 4/4 |
| Resume-after-edit | Pi | 97 | 4 | 4.1% | 0 | 6/6 |
| Resume-after-edit | Codex | 85 | 4 | 4.7% | 0 | 6/6 |
| Terminal-Bench adapted | Pi | 10 | 1 | 10.0% | 0 | Not instrumented |
| Terminal-Bench adapted | Codex | 20 | 7 | 35.0% | 0 | Not instrumented |
| SWE-bench adapted | Pi | 261 | 36 | 13.8% | 0 | Not instrumented |
| SWE-bench adapted | Codex | 251 | 66 | 26.3% | 0 | Not instrumented |
| Overall | Pi | 402 | 45 | 11.2% | 0 | 10/10 instrumented |
| Overall | Codex | 389 | 80 | 20.6% | 0 | 10/10 instrumented |

The marker is agent-visible verification, not the independent grade. External tracks do not have a comparable marker, so no conclusion about whether their agents ran tests follows from missing markers. Tool-call/error counters use each CLI’s event taxonomy; native reads, edits, and combined commands need not correspond one-to-one.

## Interpretation

- **Correctness:** No functional advantage was measured on these fixtures. All 24 pairs tied; 14 were joint passes and ten joint failures, not 24 successes. Both arms failed every repeat on all five adapted SWE-bench tasks with the same recorded category, `partial_fix`; agreement does not establish a common root cause.
- **Where Pi did better:** With matched pass rates, Pi had lower median active and wall time on maintenance, resume-after-edit, and Terminal-Bench. Its overall median active time was 61.0 s versus 76.3 s, and its P90 was 144.7 s versus 151.1 s. Pi reported fewer input, output, and total tokens on every track.
- **Where Codex did better:** On this SWE-bench slice, Codex reached its equally unsuccessful outcomes faster at the median (96.6 s active vs. 122.0 s), but not at P90 (156.4 s vs. 147.3 s). Codex showed a higher cache-hit ratio on all four tracks; most of its roughly 4.4× overall reported token count came from cache reads. Neither observation is a correctness or billing advantage.
- **Limits:** These are 12 Dev tasks with two repeats each, not a broad population estimate or an official benchmark run. No rate-limited attempt or backoff was observed, so this comparison cannot distinguish the harnesses under throttling. No holdout or external release followed. Raw metrics, snapshots, and authentication data are excluded from Git; only aggregate findings are recorded here.

`npm test` and `git diff --check` were the final local checks. This comparison does not change the shipped prompt, the public release, or the Pi core.
