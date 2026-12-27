#!/usr/bin/env bash
# Store the download agent's Claude Code token in .env without echoing it.
# Create the token on any machine where you're logged in to Claude Code: `claude setup-token`.
set -euo pipefail
cd "$(dirname "$0")/.."

read -rsp 'Claude Code token (from `claude setup-token`): ' token; echo
[[ $token =~ ^sk-ant-[A-Za-z0-9_-]{20,}$ ]] || { echo "That doesn't look like a Claude Code token (expected sk-ant-...)."; exit 1; }
# On standard input: a command's arguments are readable by every user of the machine while it runs.
printf %s "$token" | ./homeserver env set CLAUDE_CODE_OAUTH_TOKEN - >/dev/null
echo "Saved. Apply it with: docker compose up -d arr-agent"
