# Master brief: evidence and remaining decisions

The public package is an experimental release, not a demonstrated adaptive improvement. This table records what was delivered and what remains unverified. The original master brief is kept out of the distributed package.

| Brief area | Evidence | Remaining work |
|---|---|---|
| Research and source management | [Source register and design comparison](research.md), [architecture decisions](design.md). Pinned Pi 1.9.1; compared official Pi, Grok, Anthropic and OpenAI materials. | Selective research, not an exhaustive audit of every linked resource or example. Recheck version-sensitive claims on a Pi upgrade. |
| Smallest supported implementation | `/reins-verify` is an explicit package prompt. The isolated compaction candidate uses only public hooks. No Pi core, provider, or auth modifications. | No adaptive feature has met the adoption gate; no default runtime behavior was changed. |
| Automation and independent results | [Evaluation procedure](evaluation.md), [paired pilots](pilot-results.md), [stock project and upstream baselines](project-baseline.md), [crash and compaction reproduction](runtime-baseline.md). The final isolated batch passed 6/6 manual-compaction and 3/3 larger maintenance grades. | No repeated functional failure met the gate; no candidate comparison or holdout was run for compaction. Automatic compaction, live-GPT crash recovery, and multi-hour reliability remain untested. No measured gain in success, cost, or stability. |
| Security and operating limits | Separate non-root Docker runner, no host mounts or published ports, provider-domain egress allowlist. Live credentials remain in the disposable profile. [Limitations](limitations.md). | Container boundary is distinct from Pi hooks. No claim of automated resistance to all prompt injection or of privilege isolation among tools in the same runner. |
| Distribution, docs and licensing | [README](../README.md), [release procedures and checks](release.md), [MIT](../LICENSE), [NOTICE](../NOTICE.md). GitHub `v0.1.0` install, update, pinned rollback, disable, and removal were tested. | npm remains private; no new public release is requested by the latest experiments. |
| Subscription compatibility | Pi's official interactive OpenAI OAuth, model selection, tool-assisted inference, logout; separate clean public catalog test. No Codex CLI or independent OAuth client. | Natural token renewal needs observation when legitimately due. No forced expiry, token copying, or unofficial provider APIs. |

## Closeout of the current evaluation batch

The final batch used one disposable OAuth login for nine live trials. All nine passed independent grading and emitted a successful visible-check marker. Manual compaction removed the exact diagnostic value from immediate model context in six of six trials, but stock GPT recovered the correct result every time. The four-file fixture also passed all three runs. Only local metrics were exported; logout and container/network removal were verified.

Stop tuning these fixtures: neither the earlier template comparison nor the newer stock baselines justify shipping an adaptive feature. Leave `v0.1.0` intact and the compaction hint out of the installable package. This closes the current experiment with a negative adoption decision, not a claim of adaptive improvement or exhaustive validation. Reopen for a new, reproducible workflow failure or a new Pi/model version; verify renewal only when legitimately due.
