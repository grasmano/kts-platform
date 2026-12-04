# Nightly backup (SECURITY_BASELINE §14, §6.1; ARCHITECTURE §11): pg_dump of the same major
# version as the server, age for encryption, rclone for the external storage (Q-30). Images are
# pinned by digest. age is built from source with a patched Go (its release binaries carried Go
# standard library vulnerabilities, Trivy); its go.sum is checked against the Go checksum
# database. rclone is the release binary, checked against its published SHA-256. Trivy scans
# this image too.
FROM golang:1.27.3-trixie@sha256:af1bfc2614ebb1dbd31af514b78740fd678850e76498762b425ecee4c5c6ea80 AS age
ENV CGO_ENABLED=0 GOBIN=/out
RUN go install filippo.io/age/cmd/age@v1.3.2 \
    && go install filippo.io/age/cmd/age-keygen@v1.3.2

FROM postgres:16.16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8 AS fetch
ARG RCLONE_VERSION=v1.76.0
ARG RCLONE_SHA256=b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7
# curl and unzip exist only in this stage; what leaves it is checked against the digest above.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /fetch
RUN curl -fsSLo rclone.zip \
        "https://downloads.rclone.org/${RCLONE_VERSION}/rclone-${RCLONE_VERSION}-linux-amd64.zip" \
    && echo "${RCLONE_SHA256}  rclone.zip" | sha256sum -c - \
    && unzip -q rclone.zip \
    && mkdir out \
    && cp "rclone-${RCLONE_VERSION}-linux-amd64/rclone" out/

FROM postgres:16.16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8
COPY --from=age /out/ /usr/local/bin/
COPY --from=fetch /fetch/out/ /usr/local/bin/
COPY backup.sh /usr/local/bin/kts-backup
# Debian security updates of the build day; no gosu (the image runs as postgres). /backups: the
# volume of the last copies (ARCHITECTURE §11: backups-staging), owned by the image's
# unprivileged user, so that a new named volume takes this owner.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/local/bin/gosu \
    && chmod 0755 /usr/local/bin/kts-backup \
    && mkdir -p /backups \
    && chown postgres:postgres /backups
USER postgres
ENTRYPOINT ["/usr/local/bin/kts-backup"]
