# Claude Code and Codex (AGENT_PROVIDER picks one) + the `arr` client. No API keys for the *arrs live here: see services/arr-recovery/agent.py.
FROM node:26.15-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code@2.1.288 @openai/codex@0.160.0 && npm cache clean --force
COPY arr /usr/local/bin/arr
COPY runner.py /app/runner.py
COPY workspace /app/workspace
ENV HOME=/state/home DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 PYTHONUNBUFFERED=1
CMD ["python3", "/app/runner.py"]
