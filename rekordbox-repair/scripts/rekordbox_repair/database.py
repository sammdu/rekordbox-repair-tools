from __future__ import annotations

import hashlib
from collections import defaultdict
from pathlib import Path

from .files import sha256
from .sqlcipher import READ_ERRORS, SCHEMA_QUERY, ReadSession, quote, writable_columns


BATCH_SIZE = 400


def scan(reader: ReadSession, sql: str) -> dict:
    count = 0
    digest = hashlib.sha256()
    error_message = None
    try:
        with reader.query(sql) as cursor:
            for row in cursor:
                digest.update(repr(row).encode("utf-8") + b"\n")
                count += 1
    except READ_ERRORS as error:
        error_message = str(error)
    return {"count": count, "sha256": digest.hexdigest(), "error": error_message}


def analyze_database(path: Path, key: str) -> dict:
    tables = []
    indexes = []
    with ReadSession(path, key) as reader:
        objects = reader.fetch(SCHEMA_QUERY)
        partial_indexes = {row[0] for row in reader.fetch(
            "SELECT i.name FROM sqlite_schema AS s CROSS JOIN pragma_index_list(s.name) AS i "
            "WHERE s.type='table' AND i.partial"
        )}
        for kind, name, table, rootpage, _ in objects:
            if kind == "table":
                result = scan(reader, f"SELECT * FROM {quote(name)} NOT INDEXED")
                tables.append({"name": name, "rootpage": rootpage, "scan": result})
            elif kind == "index":
                if name in partial_indexes:
                    result = {"count": None, "sha256": None, "error": None, "skipped": "Partial index"}
                else:
                    result = scan(reader, f"SELECT 1 FROM {quote(table)} INDEXED BY {quote(name)}")
                indexes.append({"name": name, "table": table, "rootpage": rootpage, "scan": result})
        versions = {
            "sqlite": reader.check("SELECT sqlite_version()"),
            "sqlcipher": reader.check("PRAGMA cipher_version"),
        }
        checks = {
            "quick": reader.check("PRAGMA quick_check"),
            "integrity": reader.check("PRAGMA integrity_check"),
            "cipher": reader.check("PRAGMA cipher_integrity_check"),
            "foreign_keys": reader.check("PRAGMA foreign_key_check"),
        }
    unreadable_tables = [item["name"] for item in tables if item["scan"]["error"] is not None]
    return {
        "database": str(path.resolve()),
        "bytes": path.stat().st_size,
        "schema": [dict(zip(("type", "name", "table", "rootpage", "ddl"), row)) for row in objects],
        "versions": versions,
        "checks": checks,
        "tables": tables,
        "indexes": indexes,
        "summary": {
            "schema_objects": len(objects),
            "tables": len(tables),
            "readable_tables": len(tables) - len(unreadable_tables),
            "unreadable_tables": unreadable_tables,
            "indexes": len(indexes),
            "readable_indexes": sum(
                item["scan"]["error"] is None and item["scan"]["count"] is not None for item in indexes
            ),
            "unreadable_indexes": [item["name"] for item in indexes if item["scan"]["error"] is not None],
        },
    }


def hash_pages(reader: ReadSession, pages) -> dict:
    page_size = int(reader.fetch("PRAGMA cipher_page_size")[0][0])
    page_count = reader.path.stat().st_size // page_size
    digests = {}
    with reader.path.open("rb") as source:
        for page in pages:
            if page > page_count:
                digests[page] = None
                continue
            source.seek((page - 1) * page_size)
            data = source.read(page_size)
            digests[page] = hashlib.sha256(data).hexdigest() if len(data) == page_size else None
    return {"page_size": page_size, "sha256": digests}


def compare_snapshots(paths: list[Path], key: str, pages=None) -> dict:
    page_numbers = sorted(set(pages or []))
    if page_numbers and page_numbers[0] < 1:
        raise ValueError("--page requires a positive page number")
    snapshots = {str(path.resolve()): None for path in paths}
    report = {"snapshots": list(snapshots), "tables": {}, "different": [], "unreadable": []}
    scans = defaultdict(dict)
    raw_pages = {}
    for snapshot in snapshots:
        with ReadSession(Path(snapshot), key) as reader:
            for kind, name, _, _, _ in reader.fetch(SCHEMA_QUERY):
                if kind != "table":
                    continue
                info = reader.fetch(f"PRAGMA table_info({quote(name)})")
                primary_key = sorted((row[5], row[1]) for row in info if row[5])
                order = ",".join(quote(column) for _, column in primary_key) or "rowid"
                scans[name][snapshot] = scan(reader, f"SELECT * FROM {quote(name)} NOT INDEXED ORDER BY {order}")
            if page_numbers:
                raw_pages[snapshot] = hash_pages(reader, page_numbers)
    for name, scanned in sorted(scans.items()):
        report["tables"][name] = snapshots | scanned
        if len(scanned) != len(snapshots) or len({tuple(item.values()) for item in scanned.values()}) > 1:
            report["different"].append(name)
        if any(item["error"] is not None for item in scanned.values()):
            report["unreadable"].append(name)
    if page_numbers:
        report["raw_pages"] = raw_pages
    return report


def recover_index_values(reader, table):
    indexed = {}
    results = {}
    for _, name, _, _, partial in reader.fetch(f"PRAGMA index_list({quote(table)})"):
        names = [row[2] for row in reader.fetch(f"PRAGMA index_info({quote(name)})") if row[2]]
        if partial:
            results[name] = {"ok": False, "columns": names, "error": "Partial index"}
            continue
        projection = ",".join(["rowid"] + [quote(column) for column in names])
        result = reader.check(f"SELECT {projection} FROM {quote(table)} INDEXED BY {quote(name)}")
        results[name] = {"ok": result["ok"], "columns": names, "error": result.get("error")}
        for row in result.get("rows", []):
            indexed.setdefault(row[0], {}).update(zip(names, row[1:]))
    return indexed, results


def recover_rows(reader, select_rows, selectors, full, failed):
    placeholders = ",".join("?" for _ in selectors)
    sql = f"{select_rows} WHERE rowid IN ({placeholders})"
    try:
        full.extend(reader.fetch(sql, selectors))
    except READ_ERRORS:
        if len(selectors) == 1:
            failed.add(selectors[0])
        else:
            middle = len(selectors) // 2
            recover_rows(reader, select_rows, selectors[:middle], full, failed)
            recover_rows(reader, select_rows, selectors[middle:], full, failed)


def salvage_table(reader: ReadSession, table: str, rowid_limit: int | None = None) -> dict:
    names = writable_columns(reader.fetch, table)
    if not names:
        raise ValueError(f"Unknown table {table!r}")
    indexed = {}
    index_results = {}
    failed = set()
    partial = []
    table_scan = f"FROM {quote(table)} NOT INDEXED"
    projection = ",".join(["rowid"] + [quote(name) for name in names])
    select_rows = f"SELECT {projection} {table_scan}"
    try:
        full = reader.fetch(f"{select_rows} ORDER BY rowid")
    except READ_ERRORS:
        indexed, index_results = recover_index_values(reader, table)
        if not indexed and rowid_limit is None:
            raise ValueError(f"No rowids recovered from {table} indexes. Set --rowid-limit {table}=N to search by rowid.")
        full = []
        limit = rowid_limit or 0
        outside_range = sorted(rowid for rowid in indexed if not 1 <= rowid <= limit)
        for selectors in (range(1, limit + 1), outside_range):
            for start in range(0, len(selectors), BATCH_SIZE):
                batch = tuple(selectors[start:start + BATCH_SIZE])
                recover_rows(reader, select_rows, batch, full, failed)

        full_ids = {row[0] for row in full}
        rowid_query = f"SELECT rowid {table_scan} WHERE rowid=?"
        for rowid in sorted((indexed.keys() - full_ids) | failed):
            index_values = indexed.get(rowid, {})
            column_values = {}
            if reader.check(rowid_query, (rowid,)).get("rows"):
                for name in names:
                    if name in index_values:
                        continue
                    sql = f"SELECT {quote(name)} {table_scan} WHERE rowid=?"
                    result = reader.check(sql, (rowid,))
                    if result.get("rows"):
                        column_values[name] = result["rows"][0][0]
            if rowid in indexed or column_values:
                partial.append({"rowid": rowid, "index_values": index_values, "column_values": column_values})
        full.sort(key=lambda row: row[0])
    return {
        "table": table,
        "columns": names,
        "rowid_limit": rowid_limit,
        "index_results": index_results,
        "indexed_rowids": len(indexed),
        "full_rows": [list(row) for row in full],
        "partial_rows": partial,
        "unreadable_rowids": sorted(failed),
    }


def salvage_database(path: Path, key: str, tables=None, rowid_limits=None) -> dict:
    rowid_limits = rowid_limits or {}
    targets = tables or analyze_database(path, key)["summary"]["unreadable_tables"]
    targets = dict.fromkeys(targets + list(rowid_limits))
    with ReadSession(path, key) as reader:
        recovered = {name: salvage_table(reader, name, rowid_limits.get(name)) for name in targets}
    return {"database": str(path.resolve()), "sha256": sha256(path), "tables": recovered}
