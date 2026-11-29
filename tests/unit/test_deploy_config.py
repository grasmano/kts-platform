"""Deployment files keep the client IP trustworthy (SECURITY_BASELINE §3: the IP keys the
per-IP attempt quota and the journal)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_forwarded_headers_are_not_trusted_from_any_sender() -> None:
    for name in ("Dockerfile", "compose.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        compact = text.replace(" ", "").replace('"', "").replace("'", "")
        assert "--forwarded-allow-ips,*" not in compact, name
        assert "--forwarded-allow-ips=*" not in compact, name
        assert "FORWARDED_ALLOW_IPS:*" not in compact, name
        assert "FORWARDED_ALLOW_IPS=*" not in compact, name


def test_stored_uploads_live_on_a_volume_the_application_user_owns() -> None:
    """The module's copies survive a new container and can be written by the unprivileged user
    (SECURITY_BASELINE §8: the uploads volume, outside anything served; review WP3)."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "compose.yml").read_text(encoding="utf-8")
    assert "chown -R kts:kts /srv/kts/data" in dockerfile
    assert "ENV KTS_LA_DATA_DIR=/srv/kts/data/logistics_audit" in dockerfile
    assert dockerfile.index("chown -R kts:kts /srv/kts/data") < dockerfile.index("USER kts")
    assert compose.count("- uploads:/srv/kts/data") == 2  # web and worker
    assert "\n  uploads:" in compose
