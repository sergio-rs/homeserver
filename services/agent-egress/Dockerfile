# The agent's only way out: HTTPS CONNECT to its provider's API hosts (allow.<provider>), nothing
# else (no tailnet, no LAN). AGENT_PROVIDER picks the list at start.
FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
RUN apk add --no-cache tinyproxy
COPY tinyproxy.conf allow.claude allow.codex start.sh /etc/tinyproxy/
USER tinyproxy
CMD ["sh", "/etc/tinyproxy/start.sh"]
