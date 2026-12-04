# Nightly backup (SECURITY_BASELINE §14, §6.1; ARCHITECTURE §11): pg_dump of the same major
# version as the server, age for encryption, rclone for the external storage (Q-30). The images
# are pinned by digest; age and rclone by version and SHA-256 (the published release digests).
# Trivy scans this image too.
FROM postgres:16.16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8 AS fetch
ARG AGE_VERSION=v1.3.2
ARG AGE_SHA256=cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10
ARG RCLONE_VERSION=v1.76.0
ARG RCLONE_SHA256=b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7
# curl and unzip exist only in this stage; what leaves it is checked against the digests above.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /fetch
RUN curl -fsSLo age.tar.gz \
        "https://github.com/FiloSottile/age/releases/download/${AGE_VERSION}/age-${AGE_VERSION}-linux-amd64.tar.gz" \
    && echo "${AGE_SHA256}  age.tar.gz" | sha256sum -c - \
    && tar -xzf age.tar.gz \
    && curl -fsSLo rclone.zip \
        "https://downloads.rclone.org/${RCLONE_VERSION}/rclone-${RCLONE_VERSION}-linux-amd64.zip" \
    && echo "${RCLONE_SHA256}  rclone.zip" | sha256sum -c - \
    && unzip -q rclone.zip \
    && mkdir out \
    && cp age/age age/age-keygen "rclone-${RCLONE_VERSION}-linux-amd64/rclone" out/

FROM postgres:16.16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8
COPY --from=fetch /fetch/out/ /usr/local/bin/
COPY backup.sh /usr/local/bin/kts-backup
# The staging volume of the last copies (ARCHITECTURE §11: backups-staging), owned by the image's
# unprivileged user, so that a new named volume takes this owner.
RUN chmod 0755 /usr/local/bin/kts-backup \
    && mkdir -p /backups \
    && chown postgres:postgres /backups
USER postgres
ENTRYPOINT ["/usr/local/bin/kts-backup"]
