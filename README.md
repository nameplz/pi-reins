# Pi Reins

Pi Reins is an experimental [Pi](https://github.com/earendil-works/pi) package that adds one prompt template, `/reins-verify`. This repository also holds the evaluation code used to test that prompt and other small changes to Pi.

No change tested here won enough paired trials against stock Pi to be adopted as an improvement. In the pilot runs, stock Pi and `/reins-verify` both passed 4 of 4 trials in each suite.

## Install

The package targets Pi 1.9.1. To install the tagged release:

```sh
pi install git:github.com/nameplz/pi-reins@v0.1.0
```

To install from a checkout, run `pi install "$PWD"`. Pi then reads the prompt from the checkout instead of copying it.

Restart Pi, or run `/reload` in an open session. Sign-in and model selection stay as they are in Pi.

## Use

```text
/reins-verify Fix the decimal rounding in the invoice formatter.
```

The template asks the model to run the checks that fit the task, then report which passed, which failed, and which did not run. It cannot force the model to run a check. Put a multi-line task in quotes to keep its line breaks.

Input that does not start with `/reins-verify` reaches the model unchanged. The package adds no extensions, tools, background jobs, or system prompt text.

## Update, disable, or remove

- A tagged install stays on its tag. To change versions, remove the old source and install the new tag.
- An install without a tag follows the repository when you run `pi update <source>`.
- To disable the prompt, run `pi config`, or set `"prompts": []` on this package's entry in Pi's settings and keep its `source`.
- To uninstall, run `pi remove <source>` with the source you installed. For a checkout, that is `pi remove "$PWD"`.

## Results

These pre-fix results retain the scores and costs recorded before the v3 local grader and admission changes.

### Changes to Pi

| Change | Result | Decision |
|---|---|---|
| [`/reins-verify` prompt](docs/pilot-results.md) | Tied with stock at 4/4 in both suites | Ships as an opt-in prompt |
| [Reread hint after compaction](docs/runtime-baseline.md) | Stock passed 6/6 live trials without it, so the hint had no live comparison | Not shipped |
| [Behavior probe prompt](docs/benchmark-v2-results.md) | 1/2 against stock's 0/2 on the public contract, and 0/2 each on the adapted upstream tests | Not shipped |
| [Fresh-context diff reviewer](docs/diff-reviewer-experiment.md) | Tied with stock at 0/4 | Not shipped |
| [Contract check prompt](docs/contract-check-experiment.md) | Tied with stock at 0/4 | Not shipped |

The [evaluation closeout](docs/resume-after-edit-results.md) explains why these experiments stopped.

### Stock Pi and Codex CLI

The [v3 comparison](docs/pi-vs-codex-v3-comparison.md) ran stock Pi 1.9.1 and stock Codex CLI 0.174.0 on the same development tasks with `gpt-6.2-sol` at medium reasoning. It does not test Pi Reins.

| Suite | Pi passes | Codex passes | Pi cost | Codex cost |
|---|---:|---:|---:|---:|
| `medium-dev` | 8/8 | 8/8 | $0.47 | $0.75 |
| `resume-after-edit` | 10/10 | 10/10 | $0.50 | $0.90 |
| SWE-bench, adapted | 4/8 | 3/8 | $0.81 | $1.38 |

The table covers the 26 comparable pairs out of 28. The other two are SWE-bench pairs in which Pi timed out at 300 seconds and Codex failed grading. SWE-bench passes are counted against this repository's public contract tests. Neither CLI passed the strict grade on any SWE-bench trial.

Costs are token counts multiplied by API list prices. They do not measure ChatGPT plan usage. The tasks are a small, adapted set, so these are not official SWE-bench scores.

## Develop

The local evaluation code needs Python 3.10 or later on macOS or Linux and uses the standard library. The Docker grader image installs its own pinned dependencies. The `test:*` scripts need Pi 1.9.1. Set `PI_BIN` if it is not the `pi` on your `PATH`.

| Command | What it does |
|---|---|
| `npm test` | Runs the evaluator's unit and integration tests |
| `npm run test:pi` | Runs the real Pi CLI against a local stub model to check install, update, rollback, cancellation, session restart, and grading |
| `npm run test:runtime` | Checks crash recovery, compaction, and the experimental hooks with scripted model replies |
| `npm run test:catalog` | Downloads Pi's public model catalog without credentials or model calls |
| `npm pack --dry-run --json` | Lists the files in the npm archive |

None of these commands needs a subscription.

To summarize a results file, run `python3 eval/report.py <results.jsonl> --attempts <attempts.jsonl>`. Add `--legacy` for files recorded before v3.

Live runs use your model subscription and let the model run shell commands. Run them only in a disposable, isolated environment. The [evaluation protocol](docs/evaluation.md) gives the commands for planning, running, and grading a live comparison in Docker.

The local v3 grader runs the visible check and self-contained hidden grades in separate processes and scoring copies. A trusted supervisor compares the returned values and alone writes the verdict. Submission output and exit status cannot establish a pass. The [protocol](docs/evaluation.md#current-v3-grading-and-admission) explains the limits of this separation and how `--resume` retains completed submission and scope failures.

Generate fresh plans and admission receipts because the fixture and grader digests changed. A failing reference blocks admission. Without `--upstream-root`, the receipt lists upstream in `unverified_suites`. SWE-bench and Terminal-Bench remain blocked pending Docker reference checks.

## Documentation

- [Known limitations](docs/limitations.md)
- [Design and Pi 1.9.1 compatibility](docs/design.md)
- [Research sources](docs/research.md)
- [Release checklist](docs/release.md)

## License

[MIT](LICENSE). Pi Reins is independent of Pi, OpenAI, Grok Build, and Anthropic. [NOTICE.md](NOTICE.md) lists the projects consulted as references.
