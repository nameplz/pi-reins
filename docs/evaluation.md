# Evaluation protocol

## What has run

`npm test` validates LF-framed parsing, fixture graders against broken/reference solutions, time and output limits, and arm ordering. `npm run test:pi` runs stock Pi 1.9.1 in temporary profiles. It proves that commands are found, the installed package does not alter ordinary input/system messages in the stub requests, and opt-in expansion reaches the provider endpoint. The localhost SSE stub returns the same scripted reply for all requests; these checks are **not** GPT eval scores.

The first authenticated dev comparison completed eight runs; see [pilot results](pilot-results.md). The second, [multi-file comparison](pilot-results.md#maintenance-follow-up), completed another eight runs with the new verification signal and did not meet the preregistered gate for holdout.

A preliminary unquoted multiline template invocation normalized the whitespace in its arguments. Quoting the task preserves whitespace (covered by smoke test). The existing synthetic live tasks are deliberately single-line; future multiline fixtures must use tested Pi template quoting.

[Crash and compaction probes](runtime-baseline.md) reproduce two stock runtime behaviors offline and describe the separate, gated live compaction fixture.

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
python3 eval/run.py --plan-only --plan-out .reins/plan.json \
  --model 'openai/REPLACE-WITH-EXACT-ID' --thinking medium --suite smoke \
  --split dev --repeats 2
python3 eval/admission.py --plan .reins/plan.json --output .reins/admission.json
python3 eval/run.py --plan .reins/plan.json --admission .reins/admission.json \
  --agent-dir "$PROFILE" --output .reins/dev.jsonl --confirm-isolated-and-authorized
PI_CODING_AGENT_DIR="$PROFILE" pi auth logout openai
```

If using Pi's separate Codex plan provider, use `openai-codex` consistently for login, exact model ID and logout. Use the standard interactive flow; do not copy your existing credential file or pass tokens to the runner. A successful no-refresh check is a local preflight, not proof of token validity. A refresh test should use the same authorized runtime, when Pi naturally refreshes a legitimately expiring credential.

The `smoke` suite has two dev and two holdout tasks, and `maintenance` has four dev and two holdout tasks. The original pilot uses `smoke`; the `maintenance` suite uses small nested packages, with separate core and output adapter changes and immutable notes and tests. Holdout is never automatically scheduled after dev, and `eval/admission.py` rejects holdout plans, so a live holdout run is not currently possible. With two reps, the `smoke` dev split schedules eight agent runs (not eight provider requests: a run can span tool calls, retries and multiple requests). Authorize the full work before execution. The runner is sequential and bounds attempts, duration and stdout; it stops after a runtime failure. These are not hard provider request or token caps. Stop if actual usage exceeds the approved budget. Do not use uncontrolled retries or account rotation.

## How to interpret

- Compare pairs within each task/repetition. Both arms get the same task fixture, tools, model, requested reasoning level, runtime and clean settings, with fresh workspaces and no retained sessions. Order alternates by task and repetition. “Stock” here means unmodified Pi with extension/skill/template discovery, project context and MCP disabled; do not compare against an existing personalized profile.
- Independent pass means Pi completed and a trusted grader observed the expected behavior without changes outside the fixture's explicit editable paths in the task directory. The original scope is checked before and after grading. The grader is not tamper-proof inside the guest. Other statuses include scope violation, grade failure, Pi failure, timeout, invalid output and stream limit; never silently discard failed/partial pairs.
- Report functional success and scope violations first. Report median agent-only time, tool calls, retries and compactions, with original run counts. The metrics count a completion marker from the visible check when it appears in a successful Bash result. They also count calls that run `check.py` with a trusted Python launcher and safe flags, such as `python3 -B ./check.py`. The marker can miss redirected or truncated output, does not score final claims, and is not a tamper-proof attestation. The first pilot used exact matching only. Report provider-reported assistant-message token fields separately. Missing/ambiguous values are null; totals exclude external and compaction usage and cannot measure plan burn.
- Candidate gate: `eval/report.py` reports missing data and incomplete pairs instead of dropping them. Advance beyond dev only if all planned runs are scored, there are at least two paired verification wins (among pairs where both solutions pass), no verification losses, no paired functional regression, and no candidate scope violation. A >20% increase in median runtime or total reported assistant-message tokens, or missing token data, calls for review instead of progression. The same gate applies to holdout with the template unchanged. Passing this pilot gate is not evidence for enabling the feature by default; consider representative external maintenance tasks before a default change.
- For a later independent review of final reports, collect only a preapproved, sanitized sample in a disposable environment. The offline smoke also closes and restarts Pi, opens the same persisted session via `--session`, and confirms the resumed provider request contains the previous user and assistant messages. A separate loopback smoke aborts an active Bash call through the public RPC interface, confirms earlier work survives and the rest of the command does not run, and then resumes the session in a new Pi process. This covers orderly cancellation. The separate [runtime probes](runtime-baseline.md) cover abrupt process death and manual compaction mechanics, not GPT maintaining intent on a long task. When changing Pi version or GPT model, repeat the package smoke test and rerun the same comparison; do not pool model changes into the effect of the template.
