FROM postgres:14-alpine@sha256:e7d9e6aac7fe3232f7661da103aebc0ce38b04105b46af5e9edd5ef6bc343f20 AS pgclient
FROM ghcr.io/garethgeorge/backrest:v1.15.1@sha256:6336dc6ec7d0daf4a2256235b1191e548d2d4d93bbd038e92fbb912822a37e5d
# Match Immich's PostgreSQL major version for dump/restore compatibility.
COPY --from=pgclient /usr/local/bin/pg_dump /usr/local/bin/psql /usr/local/bin/
COPY --from=pgclient /usr/local/lib/libpq.so* /usr/local/lib/
# Backrest's releases are months apart and its Alpine packages stay as they were on release day:
# take their fixes (OpenSSH, brotli, curl, OpenSSL, musl) at each build.
# sqlite: scripts/database-copies.sh.
RUN apk upgrade --no-cache && apk add --no-cache libldap libintl lz4-libs zstd-libs krb5-libs sqlite
