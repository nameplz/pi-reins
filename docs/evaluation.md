# Evaluation protocol

## What has run

`npm test` validates LF-framed parsing, fixture graders against broken/reference solutions, time and output limits, and arm ordering. `npm run test:pi` runs stock Pi 1.9.1 in temporary profiles. It proves that commands are found, the installed package does not alter ordinary input/system messages in the stub requests, and opt-in expansion reaches the provider endpoint. The localhost SSE stub returns the same scripted reply for all requests; these checks are **not** GPT eval scores.

The first authenticated dev comparison completed eight runs; see [pilot results](pilot-results.md). The second, [multi-file comparison](pilot-results.md#maintenance-follow-up), completed another eight runs with the new verification signal and did not meet the preregistered gate for holdout.

A preliminary unquoted multiline template invocation normalized the whitespace in its arguments. Quoting the task preserves whitespace (covered by smoke test). The existing synthetic live tasks are deliberately single-line; future multiline fixtures must use tested Pi template quoting.

[Crash and compaction probes](runtime-baseline.md) reproduce two stock runtime behaviors offline and describe the separate, gated live compaction fixture.

## Current v3 grading and admission

For local suites, the grader runs the immutable visible check and each hidden check in its own Python process (`-I -S -B`) and scoring copy. This also applies to the phase-one and constraint checks on stateful tasks. Each check starts from trusted fixture files and the same verified editable bytes from the submission. Hidden grades must be self-contained. Each defines or imports its own setup and cannot rely on state from the visible check. The grader measures submission scope separately and records changes made during the probes on their copies.

The trusted supervisor reads the fixture from standard input, parses it and steps through one top-level statement or assertion at a time. It sends setup statements and requests for individual operands over a socket to the submission process. The supervisor compares the operands and is the only writer on the verdict stream. There is no v3 pass token. The submission process has standard input, output and error connected to the null device.

The outer grader checks for the required public marker in the trusted visible fixture trailer and removes that print statement before grading. A missing marker prevents a pass. Printing a copy in submission code or exiting with code zero cannot supply a verdict. A correct submission can print without a trailing newline because its output never reaches the verdict stream. A shutdown flush error (child exit 120) preserves a completed verdict.

The supervisor checks the sequence and format of replies and evaluates comparisons, membership, boolean operations, truthiness and identity with `None`, `True` or `False`. It reconstructs ordinary Python values from JSON with explicit tags for lists, tuples, sets and dictionaries. Submission-defined comparison methods do not run in the supervisor. For expected exceptions, the supervisor checks whether the expected class name appears in the reported inheritance chain. This accepts subclasses, as Python exception handlers do. The source-only section of a stateful constraint runs in the supervisor before the submission starts. It parses files as text and must never import submission code.

Keep assertions at the top level. The supervisor can also step through nonempty literal list or tuple loops with a single loop variable and simple `try/finally` blocks. A failed body ends the probe immediately, so cleanup cannot mask the original error. The supervisor rejects `match` and calls such as `answer.__eq__(x)`, `answer.__ne__(x)`, `operator.eq(answer, x)`, `startswith` and `endswith` in requests to the child. Use ordinary comparison operators and text slices in assertions. Setup statements cannot contain assertions, raises, comparisons, `and`, `or`, `not`, conditional expressions or assignment expressions. Task APIs that return booleans remain valid observations. Unsupported fixture structures yield `grader_invalid`. Changes to these fixtures and the grader invalidate prior plan and admission digests. Generate new plans and receipts for future runs. Published results retain their original grading protocol.

The processes share OS permissions. A hostile submission can fabricate socket observations, alter the child interpreter or modify files it can access. The supervisor cannot prove that an observed value came from the requested computation. Keep the grader and fixtures read-only and isolate runs from credentials and other jobs.

- A failed behavioral check, malformed submission output such as invalid JSON, or an exception attributable to editable code is a submission failure (`grade_failed` when scope passes). If a probe looks for a public function defined by the starter `solution.py` and the submission removed or renamed it, that also fails the submission. A disallowed deletion or other scope breach yields `scope_violation` when the submission is gradable.
- A `NameError`, `ImportError`, `SyntaxError`, or `OSError` that the grader cannot attribute to editable code, an editable path, or a missing starter function yields `grader_invalid`. An abrupt process exit or a NUL byte rejected without a source location can also leave the grader unable to attribute a failure. A probe that exceeds its time limit yields `grader_timeout`. These rows have no functional verdict.
- `--resume <prior.jsonl>` validates the plan and retains completed rows, including `grade_failed` and `scope_violation`, so those submissions do not get another model attempt. For submission-based grading, valid tarballs behind `submitted`, `grader_invalid`, and `grader_timeout` are kept for offline grading. Resuming from metrics alone after an inline grader fault can run that slot again. If the attempt ledger records the prior attempt and its submission directory is missing, adding `--resume-attempts <prior.attempts.jsonl>` causes resume to exit with code 2. A corrupt tarball stops resume unless explicitly quarantined.

Live execution requires an admission receipt bound to the exact Dev plan. The fixture gate runs each required local reference through the v3 grading path used for live submissions. A failing reference prevents `admitted: true`. The gate also checks that the starter and known wrong implementations fail as expected. The default checks cover `medium-dev`, `resume-after-edit`, `project`, `project-long`, `recovery`, and `compaction`. For `smoke`, `maintenance`, and `stateful` plans, pass the same Dev-only projection to `run.py --manifest` and `admission.py --dev-manifest`. Admission does not open their mixed manifests.

For `upstream`, supply `--upstream-root` to admission with the pinned archives and reference repositories listed in the [project baseline](project-baseline.md#reproduce-the-follow-ups). Supply the pinned archive directory to the planner and runner as well. Without an upstream root, the receipt lists the suite in `unverified_suites` and cannot admit an upstream plan. SWE-bench and Terminal-Bench plans return `admitted: false` because those suites have no Docker-backed reference verification in this admission gate. Static contract checks and optional Docker image checks do not satisfy that requirement. External Docker grading has not been run for this revision.

## Docker pilot environment

Use a local Docker Engine and Compose with support for `gw_priority` and isolated internal bridges. The runner image contains only the public fixtures for `medium-dev` and `resume-after-edit`. It has no graders, so the runner packs each workspace as a tar file and a separate container without credentials or network grades it. The example below compares stock Pi with the template on `medium-dev` and schedules 16 agent runs. Run every command from the repository root.

1. Build the images, then write the plan and the admission receipt on the host. Neither step calls a model. Live runs require a receipt that matches the plan, so repeat this step after changing the plan or the evaluation code.

```sh
mkdir -p .reins/live/graded
docker build -f eval/docker/Dockerfile --target runner -t pi-reins-runner:v3 .
docker build -f eval/docker/Grader.Dockerfile -t pi-reins-grader:v3 .
python3 eval/run.py --plan-only --plan-out .reins/live/plan.json \
  --model 'openai/REPLACE-WITH-EXACT-ID' --thinking medium --suite medium-dev \
  --split dev --repeats 2 --seconds 300
python3 eval/admission.py --plan .reins/live/plan.json \
  --output .reins/live/admission.json --require-docker
```

2. Start the runner, check its network limits, and sign in.

```sh
docker compose -f eval/docker/compose.yml up --build -d
docker compose -f eval/docker/compose.yml exec -T runner node --input-type=module - < eval/docker/preflight.mjs
docker compose -f eval/docker/compose.yml exec runner pi auth login openai --no-browser
docker compose -f eval/docker/compose.yml exec -T runner pi --offline --list-models
```

Open the sign-in link printed by Pi in your own browser. This environment publishes no callback port. If the browser cannot reach the loopback callback, paste the final redirect URL **only into the waiting Pi CLI prompt**, as Pi instructs. Do not paste it into agent chat, shell history or logs. The last command lists the exact model IDs. If the ID in the plan is not listed, repeat step 1 with one that is.

3. Copy the plan and receipt into the runner and run the trials. The plan supplies the model, suite, split, repeats and time limit.

```sh
for f in plan admission; do
  docker compose -f eval/docker/compose.yml exec -T runner \
    sh -c "cat > /tmp/reins-home/$f.json" < ".reins/live/$f.json"
done
docker compose -f eval/docker/compose.yml exec -T runner mkdir /tmp/reins-home/submissions
docker compose -f eval/docker/compose.yml exec -T runner python3 eval/run.py \
  --plan /tmp/reins-home/plan.json --admission /tmp/reins-home/admission.json \
  --agent-dir /tmp/reins-home/agent --https-proxy http://egress:8080 \
  --submission-dir /tmp/reins-home/submissions --output /tmp/reins-home/dev.jsonl \
  --confirm-isolated-and-authorized
```

4. Export the metrics, the attempt ledger and the submissions, then sign out and remove the containers. Never export the profile or transcript.

```sh
docker compose -f eval/docker/compose.yml exec -T runner \
  tar -C /tmp/reins-home -cf - dev.jsonl dev.jsonl.attempts.jsonl submissions | tar -xf - -C .reins/live
docker compose -f eval/docker/compose.yml exec -T runner pi auth logout openai
docker compose -f eval/docker/compose.yml down
```

5. Grade the submissions in the grader container and summarize the result. Grading runs model-written code, so do not run `eval/local_grade.py` directly on the host.

```sh
docker run --rm --network none --user "$(id -u):$(id -g)" \
  -v "$PWD/eval/medium_dev.json:/private.json:ro" \
  -v "$PWD/.reins/live:/in:ro" -v "$PWD/.reins/live/graded:/out" \
  pi-reins-grader:v3 python3 eval/local_grade.py --plan /in/plan.json \
  --private-manifest /private.json --submissions /in/submissions \
  --metrics /in/dev.jsonl --output /out/dev.jsonl
python3 eval/report.py .reins/live/graded/dev.jsonl \
  --attempts .reins/live/dev.jsonl.attempts.jsonl
```

The runner is non-root, read-only except for ephemeral runtime paths, without host mounts or published ports, and has CPU, memory and process ceilings. Its only network is an isolated bridge. An independent Squid service tunnels TLS for only `auth.openai.com:443`, `api.openai.com:443` and `chatgpt.com:443`; it does not intercept TLS or log requests. Build-time dependency fetches are separate. This setup limits destinations but does not restrict API paths, hide the account credential from processes within the runner, or enforce a provider quota. It supports Pi's `openai` provider only as configured. Stopping or recreating the runner discards its tmpfs profile and unexported results.

Verified on Docker Engine 29.9.3 / Compose 5.7.1: Pi 1.9.1 in the runner, no host mounts or published ports, denied direct external routing and public DNS in the runner, HTTP 403 for unlisted CONNECT, and TLS to both allowed hosts (unauthenticated OpenAI model listing correctly returned 401). This is **not** OAuth or model execution evidence. Pi 1.9.1's live catalog overlay uses `pi.dev/api/models/providers/openai`; the endpoint returned HTTP 200 from the operator host. It is intentionally denied inside the evaluation bridge. The warning during pilot login was consistent with that restriction; the subsequent run used Pi's built-in catalog (`--offline`), not the live overlay. Do not add the catalog host to the task-run egress allowlist merely to suppress a startup warning.

## Paired live trial on another isolated runtime (pending)

In a **disposable, user-controlled local isolated runtime**, with host folders and production credentials unmounted, install Pi 1.9.1 and Python 3.10+ on macOS/Linux. Restrict external network to sign-in/inference services needed by Pi. Pi runs shell and file tools with its OS permissions; the profile and any other secrets in the guest are in the blast radius unless protected by a separate tool boundary. A fresh working directory and the runner's confirmation flag do not create that boundary. Do not run this in the existing development environment or on CI with user subscription tokens.

```sh
PROFILE="$(mktemp -d)"
chmod 700 "$PROFILE"
PI_CODING_AGENT_DIR="$PROFILE" pi auth login openai
PI_CODING_AGENT_DIR="$PROFILE" pi --list-models
mkdir -p .reins
python3 -c 'import json; from pathlib import Path; print(json.dumps([t for t in json.loads(Path("eval/tasks.json").read_text()) if t["split"] == "dev"]))' \
  > .reins/smoke-dev.json
python3 eval/run.py --plan-only --plan-out .reins/plan.json \
  --model 'openai/REPLACE-WITH-EXACT-ID' --thinking medium --suite smoke \
  --split dev --repeats 2 --manifest .reins/smoke-dev.json
python3 eval/admission.py --plan .reins/plan.json --dev-manifest .reins/smoke-dev.json \
  --output .reins/admission.json
python3 eval/run.py --plan .reins/plan.json --admission .reins/admission.json \
  --manifest .reins/smoke-dev.json \
  --agent-dir "$PROFILE" --output .reins/dev.jsonl --confirm-isolated-and-authorized
PI_CODING_AGENT_DIR="$PROFILE" pi auth logout openai
```

If using Pi's separate Codex plan provider, use `openai-codex` consistently for login, exact model ID and logout. Use the standard interactive flow; do not copy your existing credential file or pass tokens to the runner. A successful no-refresh check is a local preflight, not proof of token validity. A refresh test should use the same authorized runtime, when Pi naturally refreshes a legitimately expiring credential.

The `smoke` suite has two dev and two holdout tasks, and `maintenance` has four dev and two holdout tasks. The original pilot uses `smoke`; the `maintenance` suite uses small nested packages, with separate core and output adapter changes and immutable notes and tests. Holdout is never automatically scheduled after dev, and `eval/admission.py` rejects holdout plans, so a live holdout run is not currently possible. With two reps, the `smoke` dev split schedules eight agent runs (not eight provider requests: a run can span tool calls, retries and multiple requests). Authorize the full work before execution. The runner is sequential and bounds attempts, duration and stdout; it stops after a runtime failure. These are not hard provider request or token caps. Stop if actual usage exceeds the approved budget. Do not use uncontrolled retries or account rotation.

## How to interpret

- Compare pairs within each task/repetition. Both arms get the same task fixture, tools, model, requested reasoning level, runtime and clean settings, with fresh workspaces and no retained sessions. Order alternates by task and repetition. “Stock” here means unmodified Pi with extension/skill/template discovery, project context and MCP disabled; do not compare against an existing personalized profile.
- A strict pass means the required independent checks passed and the submission respected the fixture's edit scope. Report functional and scope results separately, including pairs with runtime or grader faults. Run model-written code only inside the disposable OS boundary.
- Report functional success and scope violations with the original run counts, then timing, tool calls, retries and compactions. A verified visible self-check needs a recognized invocation, the pass marker in its output, and successful tool evidence. Pi uses a non-contradictory successful Bash result. Codex requires a matching command start and a structured zero exit code. Redirected or truncated output can leave a successful self-check unverified. Use independent grades to measure correctness. Report token coverage alongside cost, since missing fields can leave only a lower bound and list-price estimates do not measure subscription quota. [Comparison design](v3-comparison-design.md)
- The original template pilot required two paired verification wins among successful pairs, no verification losses, no paired functional regression, and no candidate scope violation. A >20% increase in runtime or reported tokens called for review. Those thresholds describe the pilot decision rule. Current live admission is Dev-only, and the report marks incomplete pairs. [Pilot results](pilot-results.md)
- For a later independent review of final reports, collect only a preapproved, sanitized sample in a disposable environment. The offline smoke also closes and restarts Pi, opens the same persisted session via `--session`, and confirms the resumed provider request contains the previous user and assistant messages. A separate loopback smoke aborts an active Bash call through the public RPC interface, confirms earlier work survives and the rest of the command does not run, and then resumes the session in a new Pi process. This covers orderly cancellation. The separate [runtime probes](runtime-baseline.md) cover abrupt process death and manual compaction mechanics, not GPT maintaining intent on a long task. When changing Pi version or GPT model, repeat the package smoke test and rerun the same comparison; do not pool model changes into the effect of the template.
