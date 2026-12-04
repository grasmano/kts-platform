# One image, two roles: web (uvicorn) and worker (python -m app.worker) (ARCHITECTURE §1).
# Base images are pinned by digest; Trivy scans the image in WP8.
FROM python:3.12.16-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/kts

# Debian security updates of the build day (SECURITY_BASELINE §10: Trivy).
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock

COPY app ./app
COPY migrations ./migrations

# /srv/kts/data: the uploads volume (SECURITY_BASELINE §8), outside anything served; owned by
# the application user, so that a new named volume mounted there takes this owner.
RUN groupadd --system --gid 10001 kts \
    && useradd --system --uid 10001 --gid kts --no-create-home kts \
    && mkdir -p /srv/kts/data/logistics_audit \
    && chown -R kts:kts /srv/kts/data
ENV KTS_LA_DATA_DIR=/srv/kts/data/logistics_audit
USER kts

EXPOSE 8000
# Forwarded headers are trusted only from FORWARDED_ALLOW_IPS (uvicorn default: 127.0.0.1 and ::1,
# the container itself), never from any sender: the client IP keys the per-IP attempt quota and
# the journal (SECURITY_BASELINE §3). compose.prod.yml (WP8) sets it to the Caddy address.
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
