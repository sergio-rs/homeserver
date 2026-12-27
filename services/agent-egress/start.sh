#!/bin/sh
set -eu
provider=${AGENT_PROVIDER:-claude}
[ -f "/etc/tinyproxy/allow.$provider" ] || { echo "No allow list for AGENT_PROVIDER=$provider" >&2; exit 1; }
cp "/etc/tinyproxy/allow.$provider" /tmp/allow
echo "agent-egress: allowing $(tr '\n' ' ' < /tmp/allow)"
exec tinyproxy -d -c /etc/tinyproxy/tinyproxy.conf
