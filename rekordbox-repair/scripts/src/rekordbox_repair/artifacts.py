from __future__ import annotations

import os
import shutil
import stat
import zipfile
import zlib
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from .files import sha256


SUPPORT_SUFFIXES = {".db", ".edb", ".settings", ".sync", ".json", ".zip"}
ANLZ_SUFFIXES = {".dat", ".ext", ".2ex"}
ZIP_READ_ERRORS = (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error)
ARCHIVE_ERRORS = (OSError,) + ZIP_READ_ERRORS


def bundle_files(bundle, exclude=None):
    if bundle.is_file():
        return [(bundle, bundle.name)]
    if not bundle.is_dir():
        raise FileNotFoundError(bundle)
    return [
        (path, path.relative_to(bundle).as_posix()) for path in sorted(bundle.rglob("*"))
        if not path.is_symlink() and path.is_file() and (exclude is None or not path.is_relative_to(exclude))
    ]


def classify(name):
    path = PurePosixPath(name.replace("\\", "/").lower())
    if path.name.startswith("master") and path.suffix == ".db":
        return "database"
    if path.suffix == ".xml":
        return "xml"
    if "usbanlz" in path.parts or path.suffix in ANLZ_SUFFIXES:
        return "analysis"
    if path.suffix in {".log", ".txt"}:
        return "log"
    if path.suffix in SUPPORT_SUFFIXES or path.name.endswith((".db-wal", ".db-shm", ".db-journal")):
        return "support"
    return None


def inventory(bundle: Path) -> dict:
    records = []
    for path, relative in bundle_files(bundle):
        stats = path.stat()
        record = {
            "path": relative, "bytes": stats.st_size,
            "modified": datetime.fromtimestamp(stats.st_mtime).isoformat(),
            "kind": "archive" if path.suffix.lower() == ".zip" else classify(relative),
        }
        if record["kind"] == "archive":
            try:
                with zipfile.ZipFile(path) as archive:
                    counts = Counter()
                    notable = []
                    for info in archive.infolist():
                        kind = classify(info.filename)
                        if info.is_dir() or kind is None:
                            continue
                        counts[kind] += 1
                        if kind in {"database", "xml", "log"}:
                            notable.append({
                                "path": info.filename, "bytes": info.file_size, "kind": kind,
                                "crc32": f"{info.CRC:08x}", "modified": datetime(*info.date_time).isoformat(),
                            })
                    record.update(member_counts=dict(counts), notable_members=notable)
            except (OSError, zipfile.BadZipFile) as error:
                record["error"] = str(error)
        records.append(record)
    return {
        "bundle": str(bundle),
        "files": records,
        "summary": {
            "files": len(records),
            "bytes": sum(item["bytes"] for item in records),
            "archives": sum(item["kind"] == "archive" for item in records),
        },
    }


def extract_databases(bundle: Path, destination: Path, report_path: Path | None = None) -> dict:
    files = bundle_files(bundle, destination)
    destination.mkdir(parents=True, exist_ok=True)
    records = []
    skipped = []
    seen = set()

    def register(source, stream, size, modified, crc=None):
        if size == 0:
            skipped.append({"source": source, "reason": "Empty database"})
            return
        with TemporaryDirectory(dir=destination) as directory:
            temp = Path(directory) / "snapshot"
            with temp.open("wb") as output:
                shutil.copyfileobj(stream, output)
            digest = sha256(temp)
            snapshot = destination / f"master-{digest}.db"
            if snapshot == report_path:
                raise FileExistsError(snapshot)
            try:
                os.link(temp, snapshot)
            except FileExistsError:
                if snapshot.is_symlink() or not snapshot.is_file() or sha256(snapshot) != digest:
                    raise
        records.append({
            "source": source, "bytes": size, "modified": modified, "crc32": crc,
            "sha256": digest, "snapshot": str(snapshot), "duplicate": digest in seen,
        })
        seen.add(digest)

    for path, relative in files:
        if classify(relative) == "database" or (bundle == path and path.suffix.lower() == ".db"):
            wal = path.with_name(path.name + "-wal")
            if wal.is_file() and wal.stat().st_size:
                skipped.append({"source": str(path), "reason": "Nonempty WAL. Checkpoint a copy before extracting."})
                continue
            with path.open("rb") as stream:
                stats = path.stat()
                register(str(path), stream, stats.st_size, datetime.fromtimestamp(stats.st_mtime).isoformat())
        elif path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path) as archive:
                    members = [info for info in archive.infolist() if not info.is_dir()]
                    names_with_data = {info.filename.replace("\\", "/").casefold() for info in members if info.file_size}
                    for info in members:
                        if classify(info.filename) != "database":
                            continue
                        source = f"{path}!{info.filename}"
                        if info.filename.replace("\\", "/").casefold() + "-wal" in names_with_data:
                            skipped.append({"source": source, "reason": "Nonempty WAL. Checkpoint a copy before extracting."})
                            continue
                        try:
                            with archive.open(info) as stream:
                                modified = datetime(*info.date_time).isoformat()
                                register(source, stream, info.file_size, modified, f"{info.CRC:08x}")
                        except ZIP_READ_ERRORS as error:
                            skipped.append({"source": source, "reason": str(error)})
            except ZIP_READ_ERRORS as error:
                skipped.append({"source": str(path), "reason": str(error)})
    return {"bundle": str(bundle), "unique_snapshots": len(seen), "sources": records, "skipped": skipped}


def logical_support_path(member):
    path = PurePosixPath(member.replace("\\", "/"))
    parts = path.parts
    forbidden = '<>:"|?*\0'
    if path.is_absolute() or any(
        part == ".." or part.endswith((" ", ".")) or any(c in forbidden for c in part) for part in parts
    ):
        return None
    lowered = [part.lower() for part in parts]
    if "rekordbox" in lowered:
        last = len(lowered) - 1 - lowered[::-1].index("rekordbox")
        parts = parts[last + 1:]
    if not parts or classify(parts[-1]) == "database" or parts[-1].lower().endswith((".db-wal", ".db-shm", ".db-journal")):
        return None
    relative = PurePosixPath(*parts)
    if parts[0].lower() in {"share", "keymappings", "lightingdb"}:
        return relative
    if len(parts) == 1 and classify(parts[0]) in {"xml", "analysis", "support"}:
        return relative
    return None


def remove_copied_file(path):
    if os.name == "nt" and path.exists():
        path.chmod(stat.S_IWRITE)
    path.unlink(missing_ok=True)


def merge_support(bundle: Path, destination: Path, report_path: Path | None = None) -> dict:
    if bundle.is_relative_to(destination):
        raise ValueError("Choose a separate directory for companion files")
    selected = {}
    records = []

    def select(path, relative, archive=None, info=None):
        if not (support_path := logical_support_path(relative)):
            return
        modified = datetime(*info.date_time).timestamp() if info else path.stat().st_mtime
        rank = (modified, str(path), info.filename if info else "")
        key = support_path.as_posix().casefold()
        if key not in selected or rank > selected[key][0]:
            selected[key] = (rank, support_path, path, archive, info)

    with ExitStack() as resources, ExitStack() as rollback:
        for path, relative in bundle_files(bundle, destination):
            if path.suffix.lower() != ".zip":
                select(path, relative)
                continue
            try:
                archive = resources.enter_context(zipfile.ZipFile(path))
            except zipfile.BadZipFile:
                continue
            for info in archive.infolist():
                if not info.is_dir():
                    select(path, info.filename, archive, info)
        destinations = []
        file_paths = set()
        directories = set()
        if report_path:
            file_paths.add(str(report_path).casefold())
            directories.update(report_path.parents)
        for _, relative, path, archive, info in sorted(selected.values(), key=lambda item: item[1]):
            target = destination.joinpath(*relative.parts)
            resolved = target.resolve()
            if target.is_symlink() or not resolved.is_relative_to(destination):
                raise ValueError(f"Companion path escapes destination: {relative}")
            key = str(resolved).casefold()
            if target.exists() or key in file_paths:
                raise FileExistsError(target)
            file_paths.add(key)
            directories.update(resolved.parents)
            destinations.append((target, relative, path, archive, info))
        for directory in sorted(directories):
            if str(directory).casefold() in file_paths:
                raise ValueError(f"Output path would be both a file and a directory: {directory}")
            if directory.exists() and not directory.is_dir():
                raise NotADirectoryError(directory)
        for target, relative, path, archive, info in destinations:
            target.parent.mkdir(parents=True, exist_ok=True)
            if archive is None:
                modified = datetime.fromtimestamp(path.stat().st_mtime)
                source, member, crc = path.open("rb"), None, None
            else:
                modified = datetime(*info.date_time)
                source, member, crc = archive.open(info), info.filename, f"{info.CRC:08x}"
            with source, target.open("xb") as output:
                rollback.callback(remove_copied_file, target)
                shutil.copyfileobj(source, output)
            if archive is None:
                shutil.copystat(path, target)
            else:
                timestamp = modified.timestamp()
                os.utime(target, (timestamp, timestamp))
            records.append({
                "path": relative.as_posix(), "source": str(path), "member": member, "crc32": crc,
                "modified": modified.isoformat(), "bytes": target.stat().st_size, "sha256": sha256(target),
            })
        rollback.pop_all()
    return {"files": records, "total_files": len(records), "total_bytes": sum(item["bytes"] for item in records)}
