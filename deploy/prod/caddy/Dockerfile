# The production edge (ARCHITECTURE §11, SECURITY_BASELINE §13): Caddy with the rate limit
# module, for the per-address sign-in quota (SECURITY_BASELINE §3). Both images are pinned by
# digest; the module by commit, whose go.sum entries xcaddy checks against the Go checksum
# database. Trivy scans this image too (WP8).
FROM caddy:2.11.9-builder@sha256:cda07fe9d82728c7ac44d844306d435e98131423dc7b114f05a8a8ecfff94707 AS build
RUN xcaddy build v2.11.9 \
    --with github.com/mholt/caddy-ratelimit@5625512f24f6f59d6f64fb3aafe5eecff0b286db

FROM caddy:2.11.9@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b
COPY --from=build /usr/bin/caddy /usr/bin/caddy
COPY Caddyfile /etc/caddy/Caddyfile
# An unprivileged user: Caddy listens on 8080 and 8443, Compose publishes them as 80 and 443, so
# no capability is needed. /data keeps certificates and the ACME account (a named volume).
RUN addgroup -S -g 10002 caddy \
    && adduser -S -D -H -u 10002 -G caddy caddy \
    && chown -R caddy:caddy /data /config
USER caddy
EXPOSE 8080 8443
