# Master brief: evidence and remaining decisions

The public package is an experimental release, not a demonstrated adaptive improvement. This table records what was delivered and what remained unverified at the master brief closeout. The later stock CLI comparison and current admission rules are recorded separately. [Stock CLI comparison](pi-vs-codex-v3-comparison.md) and [current evaluation protocol](evaluation.md#current-v3-grading-and-admission). The original master brief is kept out of the distributed package.

| Brief area | Evidence | Remaining work |
|---|---|---|
| Research and source management | [Source register and design comparison](research.md), [architecture decisions](design.md). Pinned Pi 1.9.1; compared official Pi, Grok, Anthropic and OpenAI materials. | Selective research, not an exhaustive audit of every linked resource or example. Recheck version-sensitive claims on a Pi upgrade. |
| Smallest supported implementation | `/reins-verify` is an explicit package prompt. The isolated compaction candidate uses only public hooks. No Pi core, provider, or auth modifications. | No adaptive feature has met the adoption gate; no default runtime behavior was changed. |
| Automation and independent results | [Paired pilots](pilot-results.md), [stock baselines](project-baseline.md), [crash and compaction reproduction](runtime-baseline.md), [v2 behavior probe](benchmark-v2-results.md), and [v2 fresh-context diff reviewer](diff-reviewer-experiment.md). Stock passed all six manual-compaction and all three larger maintenance trials; adapted SWE-bench reproduced functional failures. | No candidate comparison or holdout for compaction. Automatic compaction, live-GPT crash recovery, and multi-hour reliability remain unverified. |
| Security and operating limits | Separate non-root Docker runner, no host mounts or published ports, provider-domain egress allowlist. Live credentials stayed in the disposable profile during evaluation. [Limitations](limitations.md). | Container boundary is distinct from Pi hooks. No claim of automated resistance to all prompt injection or of privilege isolation among tools in the same runner. |
| Distribution, docs and licensing | [README](../README.md), [release procedures and checks](release.md), [MIT](../LICENSE), [NOTICE](../NOTICE.md). GitHub `v0.1.0` install, update, pinned rollback, disable, and removal were tested. | npm remains private; no new public release is requested by the latest experiments. |
| Subscription compatibility | Pi's official interactive OpenAI OAuth, model selection, tool-assisted inference, logout; separate clean public catalog test. No Codex CLI or independent OAuth client. | Natural token renewal needs observation when legitimately due. No forced expiry, token copying, or unofficial provider APIs. |

## Final closeout: Round 5 resume-after-edit

[Stock passed all three phase-one and final grades](resume-after-edit-results.md), so no reproducible failure supported a new candidate. The evaluation ended under the brief's evidence-based stopping rule. The §9 artifacts and release checks are recorded; an adaptive advantage is not demonstrated and a new release is not authorized.

## Round 4: multi-compaction stock screen

[Stock Pi passed 3/3 new stateful Dev tasks](stateful-round4-results.md) despite six manual compactions and observed long tool outputs. No functional failure qualified for confirmation or a candidate experiment. No holdout or package change.

## Round 3: independent contract check

[Offline diagnosis and the live comparison](contract-check-experiment.md) distinguish narrow tests from independent checks of public behavior. Loopback validation passed, including the retry-token accounting repair. The completed live Dev batch had 0/4 stock and 0/4 candidate passes, with one counterexample prompt per candidate trial. The gate blocked holdout and release changes. Next, establish a reproducible functional failure on a stateful workflow before designing another intervention.

## Previous closeout: v2 diff reviewer

All three new Xarray tasks failed stock screening and confirmation. The selected Xarray and Pytest tasks then yielded 0/4 passes for stock and 0/4 for the fresh-context reviewer. The reviewer ran once in each treatment trial, but there were no paired wins and no demonstrated adaptive gain. [The dev gate stopped the experiment](diff-reviewer-experiment.md) before holdout or release. This did not establish an adaptive gain.

## Earlier recovery and compaction closeout

That batch used one disposable OAuth login for nine live trials. All nine passed independent grading and emitted a successful visible-check marker. Manual compaction removed the exact diagnostic value from immediate model context in six of six trials, but stock GPT recovered the correct result every time. The four-file fixture also passed all three runs. Only local metrics were exported; logout and container/network removal were verified.

Stop tuning these fixtures: neither the earlier template comparison nor the newer stock baselines justify shipping an adaptive feature. Leave `v0.1.0` intact and the compaction hint out of the installable package. This closes the current experiment with a negative adoption decision, not a claim of adaptive improvement or exhaustive validation. Reopen for a new, reproducible workflow failure or a new Pi/model version; verify renewal only when legitimately due.
