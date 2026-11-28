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
