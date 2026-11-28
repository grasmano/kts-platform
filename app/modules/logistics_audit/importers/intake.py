"""Safe intake of an incoming workbook (R031-R035; SECURITY_BASELINE §8).

Everything here runs before an importer parses a single cell: an .xlsx file is a ZIP archive,
and a hostile or broken archive must be refused on its container, not discovered by the
parser. The checks themselves are the platform's (``check_container``).
"""

import hashlib
import uuid
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PureWindowsPath

from app.core.errors import ErrorCode as PlatformCode
from app.core.files import check_xlsx_upload
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode

ALLOWED_SUFFIX = ".xlsx"
# The name handed to the platform's check: the stored copy has a content-derived name.
CONTAINER_NAME = "upload.xlsx"
# The platform's refusals and the module's codes for the same meaning.
CONTAINER_CODES: dict[StrEnum, ErrorCode] = {
    PlatformCode.FILE_TOO_LARGE: ErrorCode.FILE_TOO_LARGE,
    PlatformCode.NOT_A_WORKBOOK: ErrorCode.NOT_A_WORKBOOK,
    PlatformCode.ARCHIVE_SUSPICIOUS: ErrorCode.ARCHIVE_SUSPICIOUS,
    PlatformCode.MACROS_NOT_ALLOWED: ErrorCode.MACROS_NOT_ALLOWED,
}


@dataclass(frozen=True)
class AcceptedFile:
    """A workbook that passed intake, stored under a name derived from its content."""

    path: Path
    sha256: str
    size_bytes: int
    original_name: str


def megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f}"


def check_container(path: Path, settings: Settings) -> None:
    """The platform's check of an uploaded workbook (``app.core.files.check_xlsx_upload``):
    size, ZIP container, zip bomb, macros, then the sheets, rows and parts as openpyxl reads
    them, all before any importer opens the file (SECURITY_BASELINE §8, D-55). It replaces the
    container check of kts-logistics-auditor, which it covers and extends.

    The user's file name is checked by ``accept``; the content checks do not depend on it. A
    refusal keeps the module's own code and text (E2001-E2004, as in the operator's
    instructions): one code per meaning within the module.
    """
    size = path.stat().st_size
    if size > settings.max_upload_bytes:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            size_mb=megabytes(size),
            limit_mb=megabytes(settings.max_upload_bytes),
        )
    try:
        check_xlsx_upload(CONTAINER_NAME, path.read_bytes(), max_bytes=settings.max_upload_bytes)
    except AppError as exc:
        own = CONTAINER_CODES.get(exc.code)
        if own is None:
            raise
        if own is ErrorCode.NOT_A_WORKBOOK and _reader_failed(exc):
            # A ZIP with a workbook that openpyxl cannot read: "damaged", as the old importer
            # reported it (R034), not "not a workbook".
            own = ErrorCode.WORKBOOK_UNREADABLE
        params = {}
        if own is ErrorCode.FILE_TOO_LARGE:
            params = {"size_mb": megabytes(size), "limit_mb": megabytes(settings.max_upload_bytes)}
        raise AppError(own, **params) from exc


def _reader_failed(error: AppError) -> bool:
    """The platform raises "not a workbook" from the reader's own exception when the package
    could not be read, and without one (or from a bad ZIP) when it is no workbook at all."""
    cause = error.__cause__
    return cause is not None and not isinstance(cause, zipfile.BadZipFile)


def stored_path(settings: Settings, sha256: str) -> Path:
    """Where an accepted file lives: named after its content, never after the user's name."""
    return settings.files_dir / f"{sha256}.xlsx"


def display_name(original_name: str) -> str:
    """The last component of a user-supplied name, whichever separator it uses."""
    return PureWindowsPath(original_name).name[:255]


def copy_limited(source: Path, target: Path, settings: Settings) -> str:
    """Copy ``source`` to a new file ``target``; return the SHA-256 of the bytes written.

    The size limit is enforced while copying, so a file that grows in a watched folder cannot
    get past it, and the hash describes exactly the stored bytes.
    """
    digest = hashlib.sha256()
    written = 0
    with source.open("rb") as reader, target.open("xb") as writer:
        for chunk in iter(lambda: reader.read(1024 * 1024), b""):
            written += len(chunk)
            if written > settings.max_upload_bytes:
                # The source size is for the message only; the limit is enforced right here.
                raise AppError(
                    ErrorCode.FILE_TOO_LARGE,
                    size_mb=megabytes(max(written, source.stat().st_size)),
                    limit_mb=megabytes(settings.max_upload_bytes),
                )
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest()


def accept(source: Path, original_name: str, settings: Settings) -> AcceptedFile:
    """Copy the file into storage, check the copy and keep it as ``<sha256>.xlsx``.

    Checks run on the private copy, never on the source: a file in a watched folder can change
    between reads, and what is checked, hashed and stored must be the same bytes. Any failure
    removes the partial copy.

    The user-supplied name is kept only as data (R034): it never becomes part of a path. Its
    extension is still checked, so that a renamed file is refused as the error text promises
    (R032); the content checks apply whatever the name says.
    """
    name = display_name(original_name)
    if PureWindowsPath(name).suffix.lower() != ALLOWED_SUFFIX:
        raise AppError(ErrorCode.NOT_A_WORKBOOK)
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    temporary = settings.files_dir / f"{uuid.uuid4().hex}.part"
    try:
        digest = copy_limited(source, temporary, settings)
        check_container(temporary, settings)
        stored = stored_path(settings, digest)
        if stored.exists():
            temporary.unlink()
        else:
            temporary.replace(stored)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return AcceptedFile(
        path=stored,
        sha256=digest,
        size_bytes=stored.stat().st_size,
        original_name=name,
    )
