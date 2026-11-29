"""How close the real workbooks come to the XLSX limits of app/core/files.py (WP3, D-55, D-57).

    python tools/la_parity/limits.py <folder>...

Measures each workbook's container and XML (sizes, counts of parts, rows, elements) and prints,
per limit, the largest value over all files and its share of the limit. Counts only: no cell, no
name and no text of a file is printed (D-57).
"""

import hashlib
import sys
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from xml.sax.handler import ContentHandler, feature_namespaces

from defusedxml.sax import make_parser

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.core import files as limits  # noqa: E402 - this repository

SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


class _Counter(ContentHandler):
    """Elements per unit (``row`` of a sheet, ``si`` of the shared strings) and outside units."""

    def __init__(self, unit: str | None) -> None:
        super().__init__()
        self.unit = (SHEET_NS, unit) if unit else None
        self.depth_in_unit = 0
        self.current = 0
        self.units = 0
        self.max_in_unit = 0
        self.outside = 0

    def startElementNS(self, name: Any, qname: Any, attrs: Any) -> None:
        if self.unit is not None and name == self.unit and self.depth_in_unit == 0:
            self.units += 1
            self.current = 0
        if self.depth_in_unit or (self.unit is not None and name == self.unit):
            self.depth_in_unit += 1
            self.current += 1
            self.max_in_unit = max(self.max_in_unit, self.current)
        else:
            self.outside += 1

    def endElementNS(self, name: Any, qname: Any) -> None:
        if self.depth_in_unit:
            self.depth_in_unit -= 1


def _count(archive: zipfile.ZipFile, member: str, unit: str | None) -> _Counter:
    handler = _Counter(unit)
    parser = make_parser()
    parser.setFeature(feature_namespaces, True)
    parser.setContentHandler(handler)
    with archive.open(member) as stream:
        parser.parse(stream)
    return handler


def measure(path: Path) -> dict[str, int]:
    found: dict[str, int] = {"upload_bytes": path.stat().st_size}
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        found["entries"] = len(infos)
        found["unpacked_bytes"] = sum(i.file_size for i in infos)
        found["ratio"] = max(
            (-(-i.file_size // i.compress_size) for i in infos if i.compress_size), default=0
        )
        found["name_chars"] = max((len(i.filename) for i in infos), default=0)
        sizes = {i.filename: i.file_size for i in infos}
        found["manifest_bytes"] = sizes.get("[Content_Types].xml", 0)
        sheets = [n for n in sizes if n.startswith("xl/worksheets/") and n.endswith(".xml")]
        found["sheets"] = len(sheets)
        strings = "xl/sharedStrings.xml"
        found["shared_strings_bytes"] = sizes.get(strings, 0)
        others = [
            size
            for name, size in sizes.items()
            if name.endswith(".xml") and name not in sheets and name != strings
        ]
        found["other_part_bytes"] = max(others, default=0)
        found["rels_elements"] = max(
            (_count(archive, n, None).outside for n in sizes if n.endswith(".rels")), default=0
        )
        if strings in sizes:
            counted = _count(archive, strings, "si")
            found["shared_strings"] = counted.units
            found["elements_per_string"] = counted.max_in_unit
            found["elements_outside_strings"] = counted.outside
        rows = per_row = outside = 0
        for name in sheets:
            counted = _count(archive, name, "row")
            rows += counted.units
            per_row = max(per_row, counted.max_in_unit)
            outside = max(outside, counted.outside)
        found["rows"] = rows
        found["elements_per_row"] = per_row
        found["elements_outside_rows"] = outside
    return found


LIMITS = {
    "upload_bytes": limits.MAX_UPLOAD_BYTES,
    "unpacked_bytes": limits.MAX_UNPACKED_BYTES,
    "entries": limits.MAX_ENTRIES,
    "ratio": limits.MAX_RATIO,
    "manifest_bytes": limits.MAX_MANIFEST_BYTES,
    "sheets": limits.MAX_SHEETS,
    "rows": limits.MAX_ROWS,
    "shared_strings_bytes": limits.MAX_SHARED_STRINGS_BYTES,
    "shared_strings": limits.MAX_SHARED_STRINGS,
    "other_part_bytes": limits.MAX_PART_BYTES,
    "elements_per_row": limits.MAX_ELEMENTS_PER_ROW,
    "elements_outside_rows": limits.MAX_ELEMENTS_OUTSIDE_ROWS,
    "elements_per_string": limits.MAX_ELEMENTS_PER_STRING,
    "elements_outside_strings": limits.MAX_ELEMENTS_OUTSIDE_STRINGS,
    "name_chars": limits.MAX_NAME_CHARS,
    "rels_elements": limits.MAX_ELEMENTS_PER_RELS,
}


def workbooks(folders: Iterable[Path]) -> list[Path]:
    seen: dict[str, Path] = {}
    for folder in folders:
        for path in sorted(folder.rglob("*.xlsx")):
            if path.is_file():
                seen.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), path)
    return list(seen.values())


def main(argv: list[str]) -> int:
    paths = workbooks(Path(a) for a in argv)
    largest: dict[str, int] = dict.fromkeys(LIMITS, 0)
    unreadable = 0
    for path in paths:
        try:
            measured = measure(path)
        except (zipfile.BadZipFile, OSError, ValueError, KeyError):
            unreadable += 1
            continue
        except Exception:  # defusedxml refusals and broken XML: counted, never shown
            unreadable += 1
            continue
        for key, value in measured.items():
            largest[key] = max(largest[key], value)
    print(f"workbooks: {len(paths)}, not measured (not a ZIP or broken XML): {unreadable}")
    print(f"{'limit':<26}{'largest':>14}{'limit value':>14}{'share':>8}")
    for key, limit in LIMITS.items():
        share = largest[key] / limit * 100
        print(f"{key:<26}{largest[key]:>14}{limit:>14}{share:>7.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
