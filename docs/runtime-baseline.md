# Crash and compaction baseline on Pi 1.9.1

This extends the [live stock baseline](project-baseline.md). It uses stock Pi with a scripted loopback provider, no account, and separate temporary workspaces. The script controls responses, not Pi's tool execution, session persistence, HTTP requests, or summary projection. Run it with `npm run test:runtime`.

| Probe | Direct observation | Not established |
|---|---|---|
| Kill the Pi parent during Bash | **3/3**: after Pi exited on `SIGKILL`, a bounded child command in the disposable workspace wrote a late side effect. The new Pi process reopened the session but did not receive that result. The earlier checkpoint remained. | How often a live GPT task hits this case, how a particular service manager handles descendants, or a safe general replay strategy. |
| Manually compact a session with long diagnostic output | **3/3**: the diagnostic tail appeared in the initial tool response sent to the model, but not in the summary request or the first resumed request. A targeted read of the unchanged log recovered it. | That GPT will omit a user requirement or fail the task. The summary in this probe was scripted. |

The crash probe kills the Pi parent only, not the runner/container; its child is bounded and can only change a disposable test workspace. `tests/pi_smoke.py` tests the distinct graceful RPC `abort` path. Do not infer from that test that `SIGKILL` stops all descendants or that a command without a saved result did not run. Treat incomplete commands as unknown state and inspect workspace side effects before any replay. Contain disposable runs at the container or job boundary; do not use a Pi hook or `killpg` alone as a security boundary. A durable execution receipt or externally managed tool job lifecycle would make recovery less ambiguous; neither is implemented here.

## Narrow experimental candidate

The documented [compaction behavior](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md) limits serialized tool output to 2,000 characters per result. `eval/candidates/compaction-hint.ts` observes only the text lengths of tool results being summarized, records only a matching compaction ID on success, and adds a short fixed hint to the first subsequent user-initiated run. It uses the public `session_before_compact`, `session_compact`, `session_compact_failed`, `before_agent_start`, `appendEntry` and `getBranch` APIs, plus the system prompt section pattern from Pi's `prompt-customizer.ts` example. It neither changes the summarizer nor saves or replays tool output. It does not run tools or grant permissions. The explicit extension is not a registered package resource.

Loopback regressions show that the hint is absent before compaction, absent from the summarization request, present after reopening a compacted session with long output, and absent on later unrelated runs and when the compacted result was short. A separate scripted run sends both arms through the complete live-runner protocol and independently grades the output. These checks prove wiring and projection, not model benefit. The hint may add unnecessary reads if the summary already suffices. It does not handle automatic compaction that completes during an already running turn, short or missing source files, or outputs whose reread has side effects.

## Historical authenticated protocol and decision rule

The commands in this section record the original stock screen. Current compaction plans require admission and run the visible shape check and the exact hidden check in separate processes and scoring copies. The default public Docker runner contains fixtures for `medium-dev` and `resume-after-edit`. [Current evaluation protocol](evaluation.md#current-v3-grading-and-admission)

`eval/compaction.json` contains two dev fixtures: reconcile a build target and reconcile a migration inventory. Phase one inspects a long report without changing it; phase two resumes from the persisted session after default/manual Pi summarization with a fixture-specific retention budget of zero. The immutable visible check verifies JSON shape; the separate grader verifies the exact result and edit scope. Only run metrics, not tool output, summaries, or transcripts, are exported. Metrics include summary request usage when Pi reports it. Both arms receive identical fixture-local settings; `--approve` is scoped to this generated fixture containing a single settings file. The CLI disables package discovery and uses no external extension for the stock arm.

1. Authenticate with Pi in the [disposable Docker environment](evaluation.md#docker-pilot-environment); run stock only, three repeats per fixture. A failed functional grade counts toward the selection gate only when the diagnostic value was absent from both the summary and the retained raw context. Infrastructure failures and failure to observe the diagnostic in phase one are not scored as stock functional failures.
2. If at least two of three stock repeats on one task are exposed functional failures, the runner permits a matched dev comparison using `--compaction-baseline <stock.jsonl>` (omit `--stock-only`). A repeated failure in the exposed group justifies a comparison; it does not by itself prove causation. Advance only with at least two exposed paired functional wins, no regressions, no verification losses or candidate scope violations, and no more than 20% time/token overhead. The report calls out missing metrics and incomplete runs. There is no compaction holdout in this checkout; construct and register an independent one only if the dev gate passes.
3. If stock passes or the candidate fails its gate, leave the extension unshipped. A raw context omission is not an improvement opportunity when native GPT recovery already handles the task.

Original stock-only command after login and authorization:

```bash
docker compose -f eval/docker/compose.yml exec -T runner sh -ec '
  python3 eval/run.py --suite compaction --stock-only --split dev --repeats 3 \
    --agent-dir "$PI_CODING_AGENT_DIR" --model openai/gpt-6.2-sol --thinking medium \
    --seconds 120 --https-proxy "$HTTPS_PROXY" --confirm-isolated-and-authorized \
    --output /tmp/reins-compaction-stock.jsonl
  python3 eval/report.py /tmp/reins-compaction-stock.jsonl
'
```

## Live stock result — 2026-12-11

Pi 1.9.1 and `openai/gpt-6.2-sol` at medium reasoning ran all six planned stock trials (two tasks, three each). Each trial used three Pi invocations, including one explicit compaction. The exact diagnostic value was absent after compaction in **6/6** trials. The unchanged stock harness and model nonetheless produced the independently graded correct result and a successful visible check in **6/6**. Median elapsed time was 26.49 s across all three phases. The reported 101,405 total tokens include summary usage; they are not a subscription quota measurement. There were 44 tool calls, three tool errors, and no identical `read` repeats; these aggregate counters do not establish unnecessary work.

**Decision:** no recurrent functional failure. No authenticated candidate arm or holdout was run. Leave the hint out of the package; this result does not establish a benefit or a general conclusion about other workloads, automatic compaction, or multi-hour sessions. Metrics are local in `.reins/compaction-stock.jsonl`. The public `v0.1.0` release is unchanged.
