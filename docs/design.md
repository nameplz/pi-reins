# Pi 1.9.1 compatibility and design

Target: Pi `1.9.1` and upstream [v1.9.1](https://github.com/earendil-works/pi/tree/v1.9.1), commit `85d8aa1104042064da11f68c1f77cbd931dbb769`. Treat the installed release's docs, CLI and examples as the compatibility contract; source locations are for explanation, not imports.

| Area | Stock behavior / public option | Reins decision |
|---|---|---|
| Agent loop and tools | Agent requests stream to a turn; tool results drive subsequent turns. `agent_end` is not necessarily settled when Pi will retry or recover; use JSON `agent_settled` and final assistant stop reason. Stock tools run as the OS user. | Do not wrap or replace the loop. Use JSON for one-shot metrics, RPC `get_commands` for package discovery. |
| Prompt and context | Project context files and tool definitions affect requests. Skill descriptions are advertised; full skill content loads on demand. Prompt templates expand the user message only when invoked. | One opt-in prompt. No persistent instructions, tools, Skills, or Themes. |
| Sessions and recovery | Pi stores a session tree; active branch becomes context. Compaction replaces history in the request but leaves original entries in the tree. Pi already supports retries, compaction, steering, follow-up, and session resume. | Use fresh ephemeral eval sessions. Stock passed the multi-compaction and resume-after-edit screens; do not add a handoff artifact without a reproduced functional failure. |
| Extensions | Official examples in this tag include `plan-mode/index.ts`, `subagent/index.ts`, `dynamic-tools.ts`, `tool-override.ts`, `handoff.ts`, `custom-compaction.ts`, `structured-output.ts`, `reload-runtime.ts`, `jev-router.ts`, `gondolin/index.ts` and `permission-gate.ts`. The prompt customizer uses `before_agent_start`; the compaction example uses `session_before_compact`; the guard uses `tool_call`. | The distributed package declares no extensions. Evaluation candidates are loaded explicitly with `pi --extension` in disposable environments. Hooks are not a sandbox. |
| Provider and auth | Pi owns model catalog, transports and OAuth. Installed subscription docs distinguish `openai` Sign in with ChatGPT vs. `openai-codex` Codex plan access (provider ID, not an external Codex CLI dependency). | Do not forward, read, emulate, or export credentials. Only preflight the documented no-refresh auth status and let Pi handle all real requests. |
| Interfaces and MCP | CLI, SDK and RPC share Pi agent/session mechanisms. Pi 1.9.1 has native MCP configuration and `--no-mcp`. | Disable MCP for comparisons; do not add servers or depend on SDK internals. |
| Distribution | Explicit `package.json` `pi.prompts`; package resources can be filtered per source. | No runtime dependencies and no extra CLI shipped. The Python runner is repository-only test tooling. |

Tagged references: [How Pi Works](https://github.com/earendil-works/pi/blob/v1.9.1/packages/coding-agent/docs/how-pi-works.md), [Packages](https://github.com/earendil-works/pi/blob/v1.9.1/packages/coding-agent/docs/packages.md), [Templates](https://github.com/earendil-works/pi/blob/v1.9.1/packages/coding-agent/docs/prompt-templates.md), [JSON events](https://github.com/earendil-works/pi/blob/v1.9.1/packages/coding-agent/docs/json.md), [Security](https://github.com/earendil-works/pi/blob/v1.9.1/packages/coding-agent/docs/security.md), [Examples](https://github.com/earendil-works/pi/tree/v1.9.1/packages/coding-agent/examples/extensions). Read-only source: `packages/coding-agent/src/core/{agent-session,prompt-templates,package-manager}.ts` and `src/modes/rpc/rpc-mode.ts`. No patch or private API calls.

## Decisions and rejected defaults

- **D1 — Measure then add structure.** Candidate: asking for evidence of completion raises useful verification without reducing task success. The hypothesis comes from external practice, not an observed GPT failure. Do not persistently inject it before testing.
- **D2 — Prompt Template before Extension.** The request is per-task and conversational. There is no event hook, timer, checkpoint, or permission change to implement for this candidate. The template did not demonstrate a gain. Retain the existing experimental resource as explicit opt-in; do not add stronger enforcement by default.
- **D3 — No mandatory planning, reviewer, delegation, or dynamic routing.** Separate context can help parallel research or independent grading; siblings editing shared files introduce overhead, conflicting changes, and termination complications. First quantify residual failures and test one intervention at a time.
- **D4 — Isolation is external to Pi Reins.** No trials against the default account profile. The clean profile is a reproducibility measure, not a security boundary. Committed reports contain aggregates and sanitized findings, not transcripts, raw tool content, or credentials.

## Candidate mechanisms and disposition

| Candidate | Public interface | Decision |
|---|---|---|
| `/reins-verify` | Explicit `pi.prompts` registration and standard prompt expansion. | Existing experimental resource only; tied on initial grades. |
| Compaction reread hint | `session_before_compact`, `session_compact` and `before_agent_start`; stock compaction is not replaced. | Loopback-verified, not compared live after stock solved all exposed cases. |
| Behavior probe | `before_agent_start` system-prompt sections, as in the upstream prompt customizer. | Insufficient paired wins; unshipped. |
| Fresh-context diff reviewer | `before_agent_start`, `agent_before_settle`, `modelRegistry.complete`, and `appendUsage`; no provider or core edits. | No paired wins; unshipped. |
| Counterexample checkpoint | `before_agent_start` and one `agent_before_settle` continuation when source changed. | No paired wins; unshipped. |

See the [evaluation closeout](resume-after-edit-results.md) for grades and limits. No further context-preservation candidate was added merely because compaction omitted data: baseline runs preserved the graded behavior.
