from __future__ import annotations

from contextlib import closing
from pathlib import Path

from .files import sha256
from .sqlcipher import connect, quote, writable_columns


REKORDBOX_CHECK_QUERIES = {
    ("contentCue",): {
        "invalid_cue_json_or_count": (
            "SELECT count(*) FROM contentCue WHERE CASE WHEN json_valid(Cues) "
            "THEN json_type(Cues)!='array' OR rb_cue_count IS NOT json_array_length(Cues) ELSE 1 END"
        ),
        "invalid_content_cue_required_fields": (
            "SELECT count(*) FROM contentCue WHERE created_at IS NULL OR created_at='' "
            "OR updated_at IS NULL OR updated_at='' OR updated_at<created_at OR rb_local_synced IS NULL"
        ),
    },
    ("djmdSongHistory", "djmdHistory"): {
        "invalid_song_history_required_fields": (
            "SELECT count(*) FROM djmdSongHistory WHERE HistoryID IS NULL OR TrackNo IS NULL "
            "OR TrackNo<=0 OR created_at IS NULL OR created_at='' OR updated_at IS NULL "
            "OR updated_at='' OR updated_at<created_at OR rb_local_usn IS NULL"
        ),
        "orphan_song_history": (
            "SELECT count(*) FROM djmdSongHistory s LEFT JOIN djmdHistory h ON h.ID=s.HistoryID WHERE h.ID IS NULL"
        ),
        "duplicate_history_track_numbers": (
            "SELECT count(*) FROM (SELECT HistoryID,TrackNo,count(*) n FROM djmdSongHistory "
            "GROUP BY HistoryID,TrackNo HAVING n>1)"
        ),
    },
}


def verification_failures(report: dict) -> list[str]:
    failures = [field for field in ("bytes", "cipher_version") if not report[field]]
    failures += [check for check in ("integrity_check", "quick_check") if report[check] != ["ok"]]
    failures += [check for check in ("cipher_integrity_check", "foreign_key_check") if report[check]]
    return failures + [check for check, count in report["rekordbox_checks"].items() if count]


def maximum_local_usn(db) -> int:
    maximum = 0
    for (table,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
        if "rb_local_usn" in writable_columns(db.execute, table):
            value = db.execute(f"SELECT max(rb_local_usn) FROM {quote(table)}").fetchone()[0]
            maximum = max(maximum, int(value or 0))
    return maximum


def verify_database(path: Path, key: str) -> dict:
    with closing(connect(path, key)) as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")]
        index_count = db.execute("SELECT count(*) FROM sqlite_schema WHERE type='index'").fetchone()[0]
        counts = {table: db.execute(f"SELECT count(*) FROM {quote(table)}").fetchone()[0] for table in tables}
        result = {
            "database": str(path.resolve()),
            "bytes": path.stat().st_size,
            "sha256": sha256(path),
            "cipher_version": db.execute("PRAGMA cipher_version").fetchone()[0],
            "integrity_check": [row[0] for row in db.execute("PRAGMA integrity_check")],
            "quick_check": [row[0] for row in db.execute("PRAGMA quick_check")],
            "cipher_integrity_check": [row[0] for row in db.execute("PRAGMA cipher_integrity_check")],
            "foreign_key_check": [list(row) for row in db.execute("PRAGMA foreign_key_check")],
            "schema": {"tables": len(tables), "indexes": index_count},
            "table_counts": counts,
            "rekordbox_checks": {},
        }
        for required_tables, queries in REKORDBOX_CHECK_QUERIES.items():
            if counts.keys() >= set(required_tables):
                result["rekordbox_checks"].update({name: db.execute(sql).fetchone()[0] for name, sql in queries.items()})
        if "agentRegistry" in tables:
            registry = db.execute(
                "SELECT int_1,created_at,updated_at FROM agentRegistry WHERE registry_id='localUpdateCount'"
            ).fetchone()
            row_max = maximum_local_usn(db)
            result["rekordbox_checks"].update({
                "missing_local_update_count": int(registry is None),
                "local_update_count_below_row_max": int(bool(registry) and int(registry[0] or 0) < row_max),
                "invalid_local_update_timestamp": int(bool(registry) and (
                    not registry[2] or (registry[1] and registry[2] < registry[1])
                )),
            })
            result["local_usn"] = {
                "registry": registry[0] if registry else None,
                "maximum_row_value": row_max,
            }
        result["passed"] = not verification_failures(result)
        return result
