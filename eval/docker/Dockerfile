# Pi runner and a TLS-tunneling allowlist proxy. No host files are mounted.
FROM node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS base

FROM base AS egress
RUN apt-get update \
 && apt-get install -y --no-install-recommends squid \
 && rm -rf /var/lib/apt/lists/*
COPY eval/docker/squid.conf /etc/squid/reins.conf
USER proxy
ENTRYPOINT ["squid", "-N", "-f", "/etc/squid/reins.conf"]

FROM base AS runner
COPY eval/docker/dev-requirements.txt /opt/reins-dev-requirements.txt
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git python3 python3-venv \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.9.1 @openai/codex@0.174.0 \
 && npm cache clean --force \
 && python3 -m venv /opt/reins-venv \
 && /opt/reins-venv/bin/pip install --no-cache-dir --only-binary=:all: -r /opt/reins-dev-requirements.txt \
 && pi --version \
 && codex --version
WORKDIR /opt/reins
COPY eval/run.py eval/report.py eval/plan.py eval/workspace.py eval/telemetry.py eval/merge_runs.py eval/export_submission.py eval/codex_adapter.py eval/compaction_trial.py eval/external_trial.py eval/swebench_adapter.py eval/tbench_adapter.py eval/stateful_trial.py eval/pricing.json eval/compaction.json eval/tasks.json eval/maintenance.json eval/medium_dev.json eval/project.json eval/project-long.json eval/upstream.json eval/stateful.json eval/resume_after_edit.json ./eval/
COPY eval/candidates/compaction-hint.ts eval/candidates/behavior-probe.ts eval/candidates/diff-reviewer.ts eval/candidates/contract-check.ts ./eval/candidates/
COPY prompts/reins-verify.md ./prompts/
# Strip hidden grading scripts and holdout splits from runner-local JSON manifests (#4)
RUN /opt/reins-venv/bin/python3 -c "import json, pathlib; \
  HIDDEN = {'grade', 'functional_grade', 'constraint_grade', 'reference_patch', 'test_patch'}; \
  [p.write_text(json.dumps([{k: v for k, v in t.items() if k not in HIDDEN} for t in data if isinstance(t, dict) and t.get('split') != 'holdout'], indent=2) + '\n') \
   for p in sorted(pathlib.Path('/opt/reins/eval').glob('*.json')) \
   if isinstance((data := json.loads(p.read_text())), list)]"
ENV HOME=/tmp/reins-home PI_CODING_AGENT_DIR=/tmp/reins-home/agent CODEX_HOME=/tmp/reins-home/codex PATH=/opt/reins-venv/bin:$PATH
USER node
CMD ["sh", "-ec", "umask 077; mkdir -p \"$PI_CODING_AGENT_DIR\" \"$CODEX_HOME\"; exec sleep infinity"]

FROM runner AS project-runner
USER root
RUN git clone --depth 1 --branch v0.1.0 https://github.com/nameplz/pi-reins.git /opt/reins-stock-snapshot \
 && test "$(git -C /opt/reins-stock-snapshot rev-parse HEAD)" = 841aee6e81943ba110c7f26b4b4171d324104a1ca209aff8cf09e6a19e9b20b5 \
 && git config --system --add safe.directory /opt/reins-stock-snapshot
USER node
