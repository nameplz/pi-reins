# Pi Reins

Pi Reins is an experimental, opt-in Pi Package for evaluating small improvements to GPT-assisted software development. It does not patch Pi, ship a provider, handle OAuth tokens, or require the Codex CLI. It has **not** yet been shown to outperform stock Pi.

## Use with Pi 1.9.1

From an existing checkout:

```sh
pi install "$PWD"
pi list
pi
```

In the Pi editor:

```text
/reins-verify Fix the decimal rounding in the invoice formatter.
```

This is a prompt template, not a verification engine. It asks the model to choose proportionate checks and report what did and did not run. Ordinary input does not invoke it. It installs no extensions, background jobs, instructions added to the system prompt, or tools. Use Pi's usual provider sign-in and model selection.

To disable the prompt, run `pi config`, or set `"prompts": []` on this package's entry in Pi's settings (preserve the source). To uninstall a local-path install, run `pi remove "$PWD"` from the same checkout. Restart Pi, or use `/reload` in an existing session. A local install follows the checkout rather than copying files.

For a pinned Git installation of the experimental release, use `pi install git:github.com/nameplz/pi-reins@v0.1.0`. A tagged or commit-pinned installation stays on that revision; remove the old source and install the new pin to upgrade or roll back. An unpinned installation follows its upstream via `pi update <source>`; no Pi core update is needed. See the [release checklist](docs/release.md) for verification status.

## Develop and evaluate

- `npm test`: evaluator unit tests (Python 3.10+; macOS/Linux).
- `npm run test:pi`: real Pi 1.9.1 CLI, Git install/update/rollback, RPC cancellation and session restart, and a loopback-only multi-file grading check; no subscription needed. Set `PI_BIN` to the pinned executable if needed.
- `npm run test:runtime`: scripted recovery, compaction, and experimental hook checks; no subscription needed.
- `npm run test:catalog`: optional network check of Pi's public model catalog, using no real credentials or inference.
- `python3 eval/report.py .reins/dev.jsonl`: offline summary of a completed or interrupted evaluation.
- `npm pack --dry-run --json`: verify the npm file list. The npm manifest is private to prevent accidental publication.
- [Evaluation protocol](docs/evaluation.md), [GPT pilot results](docs/pilot-results.md), [research](docs/research.md), [Pi compatibility and decisions](docs/design.md), [known limitations](docs/limitations.md), and [release checklist](docs/release.md).

The [evaluation closeout](docs/resume-after-edit-results.md) records the stock baselines and why no adaptive candidate was adopted. Dev gates did not justify live holdout or a new release.

MIT licensed. Pi Reins is independent of Pi, OpenAI, Grok Build, and Anthropic.
