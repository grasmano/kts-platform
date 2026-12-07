"""CI only (job prod-stack): an S3 endpoint that grants exactly what write-only credentials grant
(Q-30, review of Gate 5): objects are put, single or in parts; anything that reads, lists or
deletes gets 403 AccessDenied, as from a bucket policy of PutObject only. backup.sh uploads its copy
here; the copy must arrive and nothing may have been refused.

    python write_only_s3.py <port> <folder>

Objects land under <folder>/<bucket>/<key>. Every request is logged to <folder>/requests.log as
"<verb> <path> <status>". Signatures are not checked: the point is which requests rclone makes.
Standard library only; throwaway data only.
"""

import hashlib
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("s3")
PARTS: dict[str, dict[int, bytes]] = {}
DENIED = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>"
)


def unchunk(data: bytes) -> bytes:
    """The body of an aws-chunked upload: "<hex size>[;signature]\\r\\n<bytes>\\r\\n", ended by a
    chunk of size 0 and optional trailers (a checksum)."""
    out, at = b"", 0
    while True:
        end = data.index(b"\r\n", at)
        size = int(data[at:end].split(b";")[0], 16)
        if size == 0:
            return out
        out += data[end + 2 : end + 2 + size]
        at = end + 2 + size + 2


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def _log(self, status: int) -> None:
        with (ROOT / "requests.log").open("a", encoding="utf-8") as log:
            log.write(f"{self.command} {urlsplit(self.path).path} {status}\n")

    def _reply(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self._log(status)
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":  # an answer to HEAD has headers only
            self.wfile.write(body)

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            data = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0], 16)
                if size == 0:
                    self.rfile.readline()
                    return data
                data += self.rfile.read(size)
                self.rfile.readline()
        data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        streaming = self.headers.get("x-amz-content-sha256", "").startswith("STREAMING-")
        if streaming or "aws-chunked" in self.headers.get("Content-Encoding", ""):
            return unchunk(data)
        return data

    def _target(self) -> tuple[Path, dict[str, list[str]]]:
        url = urlsplit(self.path)
        return ROOT / unquote(url.path).lstrip("/"), parse_qs(url.query, keep_blank_values=True)

    def _deny(self) -> None:
        self._body()
        self._reply(403, DENIED, {"Content-Type": "application/xml"})

    do_GET = do_HEAD = do_DELETE = _deny

    def do_PUT(self) -> None:
        path, query = self._target()
        data = self._body()
        etag = f'"{hashlib.md5(data).hexdigest()}"'  # noqa: S324 - S3's ETag is MD5
        if "uploadId" in query:
            PARTS[query["uploadId"][0]][int(query["partNumber"][0])] = data
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self._reply(200, headers={"ETag": etag})

    def do_POST(self) -> None:
        path, query = self._target()
        self._body()
        bucket, _, key = str(path.relative_to(ROOT)).replace("\\", "/").partition("/")
        if "uploads" in query:
            upload = uuid.uuid4().hex
            PARTS[upload] = {}
            body = (
                f"<InitiateMultipartUploadResult><Bucket>{bucket}</Bucket><Key>{key}</Key>"
                f"<UploadId>{upload}</UploadId></InitiateMultipartUploadResult>"
            )
            self._reply(200, body.encode(), {"Content-Type": "application/xml"})
        elif "uploadId" in query:
            parts = PARTS.pop(query["uploadId"][0])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"".join(parts[number] for number in sorted(parts)))
            body = (
                "<CompleteMultipartUploadResult><Bucket>{}</Bucket><Key>{}</Key>"
                '<ETag>"{}-{}"</ETag></CompleteMultipartUploadResult>'
            ).format(bucket, key, "0" * 32, len(parts))
            self._reply(200, body.encode(), {"Content-Type": "application/xml"})
        else:
            self._reply(403, DENIED, {"Content-Type": "application/xml"})


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()  # noqa: S104
