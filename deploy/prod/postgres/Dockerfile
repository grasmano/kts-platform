# Production database image (ARCHITECTURE §11, SECURITY_BASELINE §10): the pinned upstream image
# with the Debian security updates of the build day, without gosu. The container runs as the
# postgres user (999) from the start, so the entrypoint never calls gosu; the binary only carried
# old Go vulnerabilities for Trivy to report. Trivy scans this image too.
FROM postgres:16.16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/local/bin/gosu
USER postgres
