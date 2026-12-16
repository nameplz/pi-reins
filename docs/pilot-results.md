# GPT pilot — 2026-12-11

Two separate development comparisons ran against the same model. The [maintenance comparison](#maintenance-follow-up) used the improved verification metric. Neither result is a claim of improvement.

Pi 1.9.1, `openai/gpt-6.2-sol`, medium reasoning, Docker Engine 29.9.3, paired dev split. Two repetitions each of `money-rounding` and `stable-groups`; eight completed agent runs. Same Pi binary, model, tools and initial fixtures in both arms. Only the candidate invoked `/reins-verify`.

| Metric | Clean stock Pi | Reins template |
|---|---:|---:|
| Independent functional passes | 4/4 | 4/4 |
| Exact `python3 check.py` invocations observed | 0 | 0 |
| Median agent duration | 20.293 s | 18.791 s |
| Tool calls (Pi-marked errors) | 20 (4) | 20 (4) |
| Input tokens reported, excluding cache reads | 14,429 | 22,750 |
| Output tokens reported | 2,030 | 2,088 |
| Cache read tokens reported | 20,480 | 10,240 |
| Total assistant-message tokens reported | 36,939 | 35,078 |

No auto-retry or compaction events in either arm. The functional grader ran independently of the assistant, so its pass does not prove the assistant ran tests. The original instrumentation looked for an exact shell-command string; 0 does **not** establish that checks were skipped. Tool error events were not attributed to a cause. The runner did not record raw commands, transcripts or provider quota. With four trials per arm and differing cache hits, the time and token differences are descriptive, not evidence of better efficiency.

**Decision:** Do not promote the candidate to a default or claim benefit. Keep it opt-in while the measurement is improved. No holdout was run for that suite. Schema 2 adds an output marker to the visible check and counts it from successful Bash results, so a different valid shell invocation can register. Real Pi with a scripted loopback response tests that the marker is captured for `python3 -B ./check.py` without an exact-command hit. This change cannot retroactively classify the first pilot. It was exercised on a real model in the maintenance follow-up below.

## Authentication and cleanup

The user completed standard OpenAI OAuth sign-in to a disposable tmpfs profile. Pi reported `ready` / `oauth`. Live catalog refresh warned and was not verified; the offline model list exposed the selected exact ID and real inference plus tool execution verified that it worked on this account. Pi logout then returned the profile to `not_ready`; both containers and networks were removed. Token renewal was not due or deliberately forced, so it remains unverified. Nothing was pushed or published.

## Reproduction identifiers

- Fixture SHA-256: `9b88213a98546cef20969c6d133f74393a0ec70f0010aee897e3a6c56e407bea`
- Template SHA-256: `edf7a2f2c864636604b108bb20284f25d8cdf10f297e0bb230c1a3f54c61db4c`
- Executed runner SHA-256 (prior to marker instrumentation): `d7e7816f3ab9d3c5c3b5c86d953ced50dba82b0c37479d22c16d910e8f3dfe1a`
- Local aggregate records: `.reins/dev-sol.jsonl` (ignored by Git); [protocol](evaluation.md).

## Maintenance follow-up

Pi 1.9.1, `openai/gpt-6.2-sol`, medium reasoning, Docker isolation, `maintenance` dev split: `rates-export` and `catalog-import`, twice each arm, 150 seconds maximum per run. The comparison changed only template use within each pair; it should not be pooled with the first suite (different tasks and instrumentation).

| Metric | Clean stock Pi | Reins template |
|---|---:|---:|
| Independent functional passes | 4/4 | 4/4 |
| Runs with successful visible-check marker | 4/4 | 4/4 |
| Median agent duration | 32.911 s | 32.597 s |
| Tool calls (Pi-marked errors) | 34 (4) | 35 (3) |
| Input tokens reported, excluding cache reads | 25,847 | 24,172 |
| Output tokens reported | 4,162 | 5,316 |
| Cache read tokens reported | 28,416 | 26,624 |
| Total assistant-message tokens reported | 58,425 | 56,112 |

Four complete pairs; zero paired verification wins, losses, functional regressions, or candidate scope violations. Neither arm emitted an auto-retry or compaction event. Each run emitted one accepted check marker. These results establish that both variants checked the visible test in this suite, not that their final reports were equally good or that either variant saves subscription allowance.

**Decision: `do_not_advance`.** Stock Pi already verified the visible check in all four runs. The candidate did not meet the minimum of two paired verification wins required before a holdout run. Keep the prompt opt-in; don't spend more on the holdout or treat small latency and token differences as a gain. Reopen for a reproducible failure that the stock behavior does not address.

The fresh isolated OAuth login was verified and all eight live runs completed. Pi logout returned the disposable profile to `not_ready` and both containers and networks were removed. No holdout model runs, forced refresh, or publication.

- Runner SHA-256: `dbb2f972b186d81b18826c977ec138c575a3a498708dc9700a786d277bce8347`
- Fixture SHA-256: `9b84e11e084efec2a3520b7e32d1ad561a1573a835b0e1fcaa790c45b9997b2d`
- Template SHA-256: `edf7a2f2c864636604b108bb20284f25d8cdf10f297e0bb230c1a3f54c61db4c`
- Local aggregate records: `.reins/maintenance-dev.jsonl` (ignored by Git); The original checkout reproduces the gate. On this checkout, use `python3 eval/report.py --legacy .reins/maintenance-dev.jsonl` for read-only analysis.
