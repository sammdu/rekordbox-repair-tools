from __future__ import annotations

import os
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .files import read_json, sha256
from .row_repairs import repair_cues, repair_history
from .sqlcipher import SCHEMA_QUERY, connect, insert_rows, quote, writable_columns
from .verify import verification_failures, verify_database


def normalize_salvage_table(path: Path, name: str, table: object) -> None:
    if not isinstance(table, dict):
        raise ValueError(f"Invalid salvage data for {name} in {path}")
    columns = table.get("columns")
    rows = table.get("full_rows")
    if not isinstance(columns, list) or not columns or any(not isinstance(column, str) for column in columns):
        raise ValueError(f"Invalid columns for {name} in {path}")
    if not isinstance(rows, list) or any(
        not isinstance(row, list) or len(row) != len(columns) + 1 or (row[0] is not None and type(row[0]) is not int)
        for row in rows
    ):
        raise ValueError(f"Each full row for {name} in {path} needs a rowid and one value per column")
    partial = table.get("partial_rows", [])
    unreadable = table.get("unreadable_rowids", [])
    if not isinstance(partial, list) or any(
        not isinstance(fragment, dict) or type(fragment.get("rowid")) is not int
        or not isinstance(fragment.get("index_values"), dict)
        or not isinstance(fragment.get("column_values", {}), dict)
        for fragment in partial
    ):
        raise ValueError(f"Invalid partial rows for {name} in {path}")
    if not isinstance(unreadable, list) or any(type(rowid) is not int for rowid in unreadable):
        raise ValueError(f"Invalid unreadable rowids for {name} in {path}")
    complete = {row[0] for row in rows}
    table["partial_rows"] = [fragment for fragment in partial if fragment["rowid"] not in complete]
    table["unreadable_rowids"] = [rowid for rowid in unreadable if rowid not in complete]


def salvage_reports(paths):
    tables = {}
    for path in paths:
        payload = read_json(path)
        if not isinstance(payload, dict) or not isinstance(payload.get("tables"), dict):
            raise ValueError(f"Expected a salvage report with a tables object in {path}")
        for name, table in payload["tables"].items():
            if name in tables:
                raise ValueError(f"{name} appears in multiple reports. Supply one --salvage report per table.")
            normalize_salvage_table(path, name, table)
            table["report"] = str(path)
            table["database"] = payload.get("database")
            table["database_sha256"] = payload.get("sha256")
            tables[name] = table
    return tables


def rebuild_database(
    database: Path, key: str, destination: Path, tables: dict,
    cues: bool = False, history: bool = False, cue_snapshot: dict | None = None,
) -> dict:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with closing(connect(database, key)) as source, ExitStack() as staging:
        objects = source.execute(SCHEMA_QUERY).fetchall()
        table_ddl = {name: ddl for kind, name, _, _, ddl in objects if kind == "table" and not name.startswith("sqlite_")}
        if unknown := tables.keys() - table_ddl.keys():
            raise ValueError(f"Unknown replacement tables: {', '.join(sorted(unknown))}")
        if cue_snapshot is not None and not cues:
            raise ValueError("--cue-salvage requires --repair-cues")
        if history and "djmdSongHistory" not in tables:
            raise ValueError("Pass a djmdSongHistory report with --salvage to use --repair-history")

        report = {"database": str(database), "sha256": sha256(database), "destination": str(destination), "tables": {}}
        destination.parent.mkdir(parents=True, exist_ok=True)
        directory = staging.enter_context(TemporaryDirectory(dir=destination.parent))
        staged = Path(directory) / destination.name
        with closing(connect(staged, key, readonly=False)) as rebuilt:
            rebuilt.execute("PRAGMA journal_mode=DELETE")
            rebuilt.execute("PRAGMA foreign_keys=OFF")
            for pragma in ("user_version", "application_id"):
                value = source.execute(f"PRAGMA {pragma}").fetchone()[0]
                rebuilt.execute(f"PRAGMA {pragma}={value}")
            for ddl in table_ddl.values():
                rebuilt.execute(ddl)

            for name in table_ddl:
                columns = writable_columns(source.execute, name)
                saved = tables.get(name)
                provenance = {}
                if saved is not None:
                    if saved["columns"] != columns:
                        raise ValueError(f"Salvage columns for {name} differ from the source database")
                    rows = (row[1:] for row in saved["full_rows"])
                    provenance = {
                        "salvage_report": saved["report"], "salvage_database": saved["database"],
                        "salvage_database_sha256": saved["database_sha256"],
                    }
                else:
                    quoted = ",".join(quote(column) for column in columns)
                    rows = source.execute(f"SELECT {quoted} FROM {quote(name)} NOT INDEXED")
                report["tables"][name] = {"copied_rows": insert_rows(rebuilt, name, columns, rows)} | provenance

            restored = {}
            if cues:
                cue_repair = repair_cues(rebuilt, tables, cue_snapshot)
                report["cue_repair"] = cue_repair
                restored["djmdCue"] = cue_repair["resolved_cue_rowids"]
                restored["contentCue"] = [row["rowid"] for row in cue_repair["reconstructed_containers"]]
            if history:
                history_repair = repair_history(rebuilt, tables["djmdSongHistory"])
                report["history_repair"] = history_repair
                restored["djmdSongHistory"] = [row["rowid"] for row in history_repair["reconstructed_rows"]]
            for name, table in tables.items():
                restored_rowids = set(restored.get(name, []))
                partial_rowids = {row["rowid"] for row in table["partial_rows"]}
                report["tables"][name]["unresolved_partial_rowids"] = sorted(partial_rowids - restored_rowids)
                unreadable_rowids = set(table["unreadable_rowids"])
                report["tables"][name]["unresolved_rowid_probes"] = sorted(unreadable_rowids - restored_rowids)

            if any(name == "sqlite_sequence" for _, name, _, _, _ in objects):
                for name, sequence in source.execute("SELECT name,seq FROM sqlite_sequence"):
                    result = rebuilt.execute(
                        "UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name=?", (sequence, name)
                    )
                    if not result.rowcount:
                        rebuilt.execute("INSERT INTO sqlite_sequence VALUES (?,?)", (name, sequence))
            for kind, _, _, _, ddl in objects:
                if kind in {"index", "view", "trigger"} and ddl:
                    rebuilt.execute(ddl)
            rebuilt.commit()

        verification = verify_database(staged, key)
        if failed := verification_failures(verification):
            raise ValueError(f"Rebuild failed verification ({', '.join(failed)})")
        verification["database"] = str(destination)
        report["verification"] = verification
        os.link(staged, destination)
    return report
