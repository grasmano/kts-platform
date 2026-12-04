"""Smoke check of the production edge (SECURITY_BASELINE §9, §12, §13, §15 items 2, 4, 7).

Standard library only: it runs in CI against the staging stack and on the owner's machine against
production after a release (runbook). It prints one line per check, never a response body, and
exits 1 if any check fails.

    python deploy/prod/smoke_check.py --domain kts.example.ee
    python deploy/prod/smoke_check.py --domain kts.localhost --address 127.0.0.1 --insecure \
        --rate-limit

``--rate-limit`` sends 25 sign-in attempts: the client address is then refused for a minute.
"""

from __future__ import annotations

import argparse
import http.client
import socket
import ssl
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# The headers every application response carries (SECURITY_BASELINE §13; app/core/middleware.py).
EXPECTED_HEADERS: Mapping[str, str] = {
    "content-security-policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; "
        "object-src 'none'"
    ),
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "cross-origin-opener-policy": "same-origin",
}
# API documentation is closed in production (SECURITY_BASELINE §12, §15 item 7).
CLOSED_PATHS = ("/docs", "/redoc", "/openapi.json")
UPLOAD_PATH = "/api/logistics-audit/imports"
SIGN_IN_PATH = "/login"
# Ports that must not answer from outside: PostgreSQL and the application itself.
DEFAULT_CLOSED_PORTS = (5432, 8000)
RATE_LIMIT_ATTEMPTS = 25


@dataclass(frozen=True)
class Reply:
    status: int
    headers: Mapping[str, str]
    tls_version: str | None = None
    # The exception type when there was no answer (status 0).
    error: str | None = None

    def describe(self) -> str:
        return f"status {self.status}" if self.status else f"no answer ({self.error})"


def header_problems(headers: Mapping[str, str]) -> list[str]:
    """What is missing or different from the expected security headers (names in lower case)."""
    problems = []
    for name, expected in EXPECTED_HEADERS.items():
        actual = headers.get(name)
        if actual is None:
            problems.append(f"{name} missing")
        elif actual != expected:
            problems.append(f"{name} differs")
    if "server" in headers:
        problems.append("server header present")
    return problems


def redirect_problems(reply: Reply, domain: str) -> list[str]:
    location = reply.headers.get("location")
    problems = []
    if reply.status not in (301, 308):
        problems.append(f"{reply.describe()}, expected 308")
    if location != f"https://{domain}/healthz":
        problems.append("location is not the HTTPS address of the same path")
    return problems


def refused_by_edge(reply: Reply) -> bool:
    """A 429 written by Caddy, not by the application: it has none of the application headers."""
    return reply.status == 429 and "content-security-policy" not in reply.headers


class _Connection(http.client.HTTPSConnection):
    """HTTPS to ``address`` with ``domain`` as the TLS server name and the Host header."""

    def __init__(self, domain: str, port: int, address: str, context: ssl.SSLContext) -> None:
        super().__init__(domain, port, context=context, timeout=10)
        self._address = address
        self._context = context

    def connect(self) -> None:
        raw = socket.create_connection((self._address, self.port), timeout=10)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


@dataclass(frozen=True)
class Target:
    domain: str
    address: str
    http_port: int
    https_port: int
    context: ssl.SSLContext

    def request(
        self, method: str, path: str, body: bytes | None = None, *, tls: bool = True
    ) -> Reply:
        connection: http.client.HTTPConnection
        if tls:
            connection = _Connection(self.domain, self.https_port, self.address, self.context)
        else:
            connection = http.client.HTTPConnection(self.address, self.http_port, timeout=10)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", self.domain)
            if body is not None:
                connection.putheader("Content-Type", "application/x-www-form-urlencoded")
                connection.putheader("Content-Length", str(len(body)))
            connection.endheaders()
            if body is not None:
                try:
                    connection.send(body)
                except OSError:
                    # A server refusing a large body answers and closes before reading it all;
                    # its answer is still there to read.
                    pass
            response = connection.getresponse()
            response.read()
            version = None
            if isinstance(connection.sock, ssl.SSLSocket):
                version = connection.sock.version()
            return Reply(
                response.status,
                {name.lower(): value for name, value in response.getheaders()},
                version,
            )
        except (OSError, http.client.HTTPException) as exc:
            return Reply(0, {}, None, type(exc).__name__)
        finally:
            connection.close()


def port_is_closed(address: str, port: int) -> bool:
    try:
        with socket.create_connection((address, port), timeout=3):
            return False
    except OSError:
        return True


def run(target: Target, closed_ports: Iterable[int], rate_limit: bool) -> list[tuple[str, str]]:
    """(check, problem) pairs; an empty problem means the check passed."""
    results: list[tuple[str, str]] = []

    def record(name: str, problems: list[str]) -> None:
        results.append((name, "; ".join(problems)))

    record(
        "http redirects to https",
        redirect_problems(target.request("GET", "/healthz", tls=False), target.domain),
    )

    health = target.request("GET", "/healthz")
    tls_problems = [] if health.tls_version in ("TLSv1.2", "TLSv1.3") else ["old TLS"]
    record("tls 1.2 or newer", tls_problems)
    record("healthz answers", [] if health.status == 200 else [health.describe()])
    record("security headers", header_problems(health.headers))

    ready = target.request("GET", "/readyz")
    record("readyz answers", [] if ready.status == 200 else [ready.describe()])

    for path in CLOSED_PATHS:
        reply = target.request("GET", path)
        record(f"{path} closed", [] if reply.status == 404 else [reply.describe()])

    big = b"x" * (2 * 1024 * 1024)
    # Not a sign-in path: the edge quota must not answer first.
    reply = target.request("POST", "/healthz", big)
    record("1 MB body limit", [] if reply.status == 413 else [f"{reply.describe()}, expected 413"])
    reply = target.request("POST", UPLOAD_PATH, big)
    upload_ok = reply.status not in (0, 413)
    record("upload route takes 2 MB", [] if upload_ok else [reply.describe()])

    for port in closed_ports:
        closed = port_is_closed(target.address, port)
        record(f"port {port} closed", [] if closed else ["port answers"])

    if rate_limit:
        replies = [
            target.request("POST", SIGN_IN_PATH, b"login=x") for _ in range(RATE_LIMIT_ATTEMPTS)
        ]
        refused = any(refused_by_edge(reply) for reply in replies)
        record("sign-in quota at the edge", [] if refused else ["no 429 from Caddy"])
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--domain", required=True)
    parser.add_argument("--address", help="connect here instead of resolving the domain")
    parser.add_argument("--http-port", type=int, default=80)
    parser.add_argument("--https-port", type=int, default=443)
    parser.add_argument(
        "--closed-ports",
        default=",".join(str(port) for port in DEFAULT_CLOSED_PORTS),
        help="ports that must not answer, comma separated",
    )
    parser.add_argument("--insecure", action="store_true", help="staging: Caddy's internal CA")
    parser.add_argument("--rate-limit", action="store_true", help="also test the sign-in quota")
    args = parser.parse_args(argv)

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if args.insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    address = args.address or socket.gethostbyname(args.domain)
    target = Target(args.domain, address, args.http_port, args.https_port, context)
    ports = [int(port) for port in args.closed_ports.split(",") if port.strip()]

    results = run(target, ports, args.rate_limit)
    for name, problem in results:
        print(f"FAIL {name}: {problem}" if problem else f"OK   {name}")
    return 1 if any(problem for _, problem in results) else 0


if __name__ == "__main__":
    sys.exit(main())
