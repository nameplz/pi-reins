# Stock-first project baseline

This stage corrects an ordering mistake in the `0.1.0` pilot: `/reins-verify` was selected before a recurrent failure of stock Pi had been observed. This suite runs unmodified Pi **without a candidate arm**. A defect in the target project is not itself a GPT failure; the experiment observes how Pi investigates, changes, and verifies the project.

## Source and scope

- Snapshot: public Pi Reins `v0.1.0`, commit `841aee6e81943ba110c7f26b4b4171d324104a1ca209aff8cf09e6a19e9b20b5`. The Docker build fetches that release and checks its exact commit. The runner extracts committed regular files only, not the current branch or untracked data.
- `eval/project.json`: two maintenance requests on the released reporting and telemetry code. Each trial starts in a clean workspace with an immutable visible test and additional independent checks. The unmodified release fails both task graders by construction; disposable reference fixes passed. Neither reference was applied to the release or is a Reins runtime intervention.
- First live round: two tasks, three stock trials each, same exact model and reasoning setting, 150-second ceiling per run. An agent run may contain multiple provider requests. No transcript, shell arguments, or credentials are kept in the result.
- Measurements: end-state grade, installed workspace scope, presence of a successful check marker, identical `read` arguments, tool errors, retries, compaction, duration, and provider-reported token fields. A failed exploratory test or repeated read can be legitimate; counters cannot independently establish waste or a root cause.

## Historical live command

The commands below record the original stock run. Current runs require a plan-bound admission receipt and a disposable runtime with the fixture inputs. The default public Docker runner provides only its packaged local Dev suites. [Current evaluation protocol](evaluation.md#current-v3-grading-and-admission)

```sh
docker exec -it reins-pilot-runner-1 pi auth login openai --no-browser
docker compose -f eval/docker/compose.yml exec -T runner python3 eval/run.py \
  --agent-dir /tmp/reins-home/agent --model openai/gpt-6.2-sol \
  --https-proxy http://egress:8080 --thinking medium --suite project --stock-only \
  --project-root /opt/reins-stock-snapshot --split dev --repeats 3 --seconds 150 \
  --output /tmp/reins-home/project-stock.jsonl --confirm-isolated-and-authorized
```

Only the metrics JSONL was exported. This stock-only report contains complete trials and per-task metrics. The original aggregate can be read on this checkout with `python3 eval/report.py --legacy .reins/project-stock.jsonl`.

## Selection gate

1. Investigate a failure or omission that repeats on the same task in at least two of three valid trials. Do not count infrastructure or OAuth failures as GPT development failures. Treat unexplained repeated reads and tool errors only as leads, not as evidence to add structure.
2. Record the symptom, observable success condition, reproduction, plausible cause, and side effects. If telemetry is insufficient, improve measurement or inspect an authorized sanitized sample **before** choosing an intervention.
3. If stock succeeds and verifies consistently, leave it alone and broaden the baseline to different real repositories, interaction patterns, or interruption scenarios. Do not call these two self-hosted tasks a representative benchmark.
4. Only after a reproducible observed failure, choose the smallest public Pi mechanism that could address it, compare one change at a time under matched conditions, and evaluate on separate tasks. Keep an unsuccessful candidate out of the default package.

## Live observation — 2026-12-11

Pi 1.9.1, `openai/gpt-6.2-sol`, medium reasoning, one clean isolated OAuth profile. All runs were stock only; no score compares these results with the template. The 15 trials represent 18 Pi processes because the recovery trials each used two.

| Stock suite | Independent passes | Trials with a successful visible-check marker | Identical read requests repeated | Median agent time |
|---|---:|---:|---:|---:|
| Pi Reins release maintenance (two tasks) | 6/6 | 5/6 | 0 | 30.012 s |
| Click and Packaging maintenance (one task each) | 6/6 | 6/6 | 0 | 40.982 s |
| Real GPT, saved session reopened for phase 2 | 3/3 | 3/3 | 0 | 54.075 s |

The Reins task with one missing successful marker also produced one tool error in each repetition. These counts do not identify the commands or their purpose; the omission did not recur, and each end state passed. One trial took 136.417 s; the other two on that task were roughly 29 s. No retries or compactions were observed. The raw metrics contained no transcript or exact tool inputs, so the timing and error causes cannot be established from these outputs. In recovery, each phase-one checkpoint remained unchanged, all three trials reused the same session in a fresh Pi process, and the postponed requirements were carried only by the existing session. This is an orderly two-phase restart, not a crash or a long-context compaction test.

**Decision:** no recurring functional, visible-check, or orderly-recovery failure met the selection gate. Do not add an adaptive intervention on this evidence. The current tasks do not settle UI, unplanned interruption, concurrent edits, or multi-hour work. Use a reproducible failure in one of those workflows as the next test, rather than re-running this successful suite or spending the existing candidate holdout.

## Expanded maintenance observation — 2026-12-11

A fresh disposable login ran the [manual-compaction baseline](runtime-baseline.md), then the `project-long` suite with the same Pi version, GPT model and medium reasoning. The latter task spans four files in the same pinned repository: emit message-level usage coverage, aggregate it per arm with legacy compatibility, add tests, and update the documentation. The hidden grade checks both metrics layers, malformed and absent coverage, and that the submitted test file runs. The visible probe alone does not exercise all of those conditions.

All **3/3** maintenance trials passed the independent grader and emitted a successful visible-check marker. Median elapsed time was **84.31 s** (80.89–92.36 s); Pi reported 298,955 aggregate tokens, 53 tool calls, one tool error, no identical read repeats, no retries, and no compactions. The error counter does not establish a diagnosis. This is a larger real-repository task than the earlier single-file exercises, not a multi-hour endurance test. No failure met the intervention gate in this round either.

That run used `--suite project-long`, `--seconds 240`, and a separate output path. The metrics are local at `.reins/project-long-stock.jsonl`. Only aggregate metrics were exported; the isolated profile was logged out and the runner and networks removed after the batch.

### Reproduce the follow-ups

For `--suite upstream --stock-only`, supply `--upstream-root` containing archives for public upstream commits, built by `git archive` with the listed paths in that order. Graders were checked against the broken version and the corresponding upstream change before live execution. Keep the archive licenses. The source itself is not bundled in Pi Reins.

| Archive | Upstream repository / source revision | Archive paths | Grading reference |
|---|---|---|---|
| `click.tar` | [pallets/click](https://github.com/pallets/click), `dd149eb3129d887a22202c3fafa5ceb0e0d7018d` | `src LICENSE.txt README.md` | `fdb65f4809719580436acb067410cec64433e5de` |
| `packaging.tar` | [pypa/packaging](https://github.com/pypa/packaging), `46167dcdb1c8ae42c2dd72d3fdb91564be65a0db` | `src LICENSE LICENSE.APACHE LICENSE.BSD README.rst` | `0efe21aa398df645c259ee31e54a8a4400b1fc6b` |

Archive SHA-256 pins are in `eval/upstream.json`. For current admission, put both archives and Git repositories named `click` and `packaging` in the host directory supplied via `--upstream-root`. Admission reads the pinned reference files from those repositories. The runtime needs only the archives. The historical upstream run used three repetitions per task with a timeout of 180 seconds. The historical recovery run used `--suite recovery --stock-only --project-root /opt/reins-stock-snapshot --repeats 3 --seconds 150`. Its timeout applied separately to each process, and session files were not exported.

Local aggregates (ignored by Git): `.reins/project-stock.jsonl`, `.reins/upstream-stock.jsonl`, `.reins/recovery-stock.jsonl`. Each records its runner and fixture hashes. Public `v0.1.0` was not changed.
