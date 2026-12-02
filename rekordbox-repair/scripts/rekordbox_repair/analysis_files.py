from __future__ import annotations

import zipfile
from itertools import chain
from pathlib import Path
from struct import Struct

from pyrekordbox.anlz import AnlzFile

from .artifacts import ANLZ_SUFFIXES, ARCHIVE_ERRORS, bundle_files


HEADER = Struct(">4sII")


def inspect_file(path: Path, archive=None, member=None) -> dict:
    label = str(path) if member is None else f"{path}!{member.filename}"
    try:
        data = path.read_bytes() if archive is None else archive.read(member)
    except ARCHIVE_ERRORS as error:
        return {"path": label, "error": str(error)}

    try:
        if len(data) < HEADER.size:
            raise ValueError("Truncated analysis file header")
        kind, offset, size = HEADER.unpack_from(data)
        if kind != b"PMAI" or not HEADER.size <= offset <= size <= len(data):
            raise ValueError("Invalid analysis file header")
        while offset < size:
            if size - offset < HEADER.size:
                raise ValueError(f"Truncated tag header at byte {offset}")
            _, header_size, tag_size = HEADER.unpack_from(data, offset)
            if not HEADER.size <= header_size <= tag_size <= size - offset:
                raise ValueError(f"Invalid tag length at byte {offset}")
            offset += tag_size
        parsed = AnlzFile.parse(data)
        cues = []
        for tag_type in ("PCOB", "PCO2"):
            for tag in parsed.getall_tags(tag_type):
                content = tag.content
                cues.append({
                    "tag": tag_type,
                    "cue_type": str(getattr(content, "cue_type", getattr(content, "type", None))),
                    "entries": len(content.entries),
                })
        return {"path": label, "bytes": len(data), "tag_types": parsed.tag_types, "cue_tags": cues}
    except Exception as error:
        return {"path": label, "bytes": len(data), "error": f"{type(error).__name__}: {error}"}


def inspect_analysis(paths: list[Path]) -> dict:
    records = []
    for path, _ in chain.from_iterable(map(bundle_files, paths)):
        suffix = path.suffix.lower()
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(path) as archive:
                    for member in archive.infolist():
                        if not member.is_dir() and Path(member.filename).suffix.lower() in ANLZ_SUFFIXES:
                            records.append(inspect_file(path, archive, member))
            except ARCHIVE_ERRORS as error:
                records.append({"path": str(path), "error": str(error)})
        elif suffix in ANLZ_SUFFIXES:
            records.append(inspect_file(path))
    return {
        "files": records,
        "summary": {
            "files": len(records),
            "parse_errors": sum("error" in item for item in records),
            "files_with_cues": sum(
                any(tag["entries"] for tag in item.get("cue_tags", [])) for item in records
            ),
        },
    }
