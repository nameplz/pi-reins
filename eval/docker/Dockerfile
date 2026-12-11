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
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git python3 \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.9.1 \
 && npm cache clean --force \
 && pi --version
WORKDIR /opt/reins
COPY eval/run.py eval/report.py eval/compaction_trial.py eval/compaction.json eval/tasks.json eval/maintenance.json eval/project.json eval/project-long.json eval/upstream.json ./eval/
COPY eval/candidates/compaction-hint.ts ./eval/candidates/
COPY prompts/reins-verify.md ./prompts/
ENV HOME=/tmp/reins-home PI_CODING_AGENT_DIR=/tmp/reins-home/agent
USER node
CMD ["sh", "-ec", "umask 077; mkdir -p \"$PI_CODING_AGENT_DIR\"; exec sleep infinity"]

FROM runner AS project-runner
USER root
RUN git clone --depth 1 --branch v0.1.0 https://github.com/nameplz/pi-reins.git /opt/reins-stock-snapshot \
 && test "$(git -C /opt/reins-stock-snapshot rev-parse HEAD)" = 841aee6e81943ba110c7f26b4b4171d324104a1ca209aff8cf09e6a19e9b20b5 \
 && git config --system --add safe.directory /opt/reins-stock-snapshot
USER node
