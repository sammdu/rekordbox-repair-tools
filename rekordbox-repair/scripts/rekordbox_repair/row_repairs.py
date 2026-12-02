from __future__ import annotations

import json
from collections import defaultdict
from uuid import uuid4

from .sqlcipher import insert_rows
from .verify import maximum_local_usn


SENTINEL_TIMESTAMP = "2000-01-01 00:00:00.000 +00:00"
CUE_JSON_FIELDS = (
    "ID", "ContentID", "InMsec", "InFrame", "InMpegFrame", "InMpegAbs",
    "OutMsec", "OutFrame", "OutMpegFrame", "OutMpegAbs", "Kind", "Color",
    "ColorTableIndex", "ActiveLoop", "Comment", "BeatLoopSize", "CueMicrosec",
    "InPointSeekInfo", "OutPointSeekInfo", "ContentUUID", "UUID", "created_at", "updated_at",
)


def fragment_fields(fragment):
    fields = dict(fragment.get("column_values", {}))
    fields.update(fragment["index_values"])
    return fields


def recovered_fields(fragment):
    fields = fragment_fields(fragment)
    if fields.get("ID") is None:
        raise ValueError(f"Recover the ID for rowid {fragment['rowid']} before rebuilding")
    return fields


def describe_repair(fragment, exact, repaired):
    return {
        "rowid": fragment["rowid"],
        "ID": exact["ID"],
        "reconstructed_fields": {
            name: value for name, value in repaired.items() if name not in exact or exact[name] != value
        },
    }


def fill_timestamps(fields, related):
    created, updated = related or (None, None)
    fields["created_at"] = fields.get("created_at") or created or SENTINEL_TIMESTAMP
    candidate = fields.get("updated_at") or updated or fields["created_at"]
    fields["updated_at"] = max(fields["created_at"], candidate)


def cue_candidates(db, columns, cue_snapshot):
    if cue_snapshot:
        snapshot_columns = cue_snapshot["columns"]
        if set(snapshot_columns) != set(columns):
            raise ValueError("Alternate djmdCue salvage columns differ from the source database")
        for row in cue_snapshot["full_rows"]:
            yield "alternate snapshot", dict(zip(snapshot_columns, row[1:]))
    for container_id, value in db.execute('SELECT ID,Cues FROM "contentCue" ORDER BY ID'):
        entries = json.loads(value) if value is not None else []
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError(f"contentCue {container_id} must contain a JSON array of cue objects")
        for entry in entries:
            yield f"contentCue {container_id}", entry


def repair_cues(db, tables, cue_snapshot):
    cursor = db.execute('SELECT * FROM "djmdCue" ORDER BY ID')
    columns = [column[0] for column in cursor.description]
    id_position = columns.index("ID")
    cue_rows = {str(row[id_position]): dict(zip(columns, row)) for row in cursor}
    direct_source = tables.get("djmdCue", {}).get("database") or "primary database"
    source_by_id = dict.fromkeys(cue_rows, direct_source)
    recovered = []
    conflicts = []
    for source, candidate in cue_candidates(db, columns, cue_snapshot):
        cue_id = candidate.get("ID")
        if cue_id is None:
            raise ValueError(f"Cue without ID in {source}")
        cue_id = str(cue_id)
        if cue_id in cue_rows:
            current = cue_rows[cue_id]
            differences = [
                field for field, value in candidate.items()
                if field in current and value is not None and current[field] != value
            ]
            if differences:
                conflicts.append({
                    "ID": cue_id, "selected": source_by_id[cue_id], "other": source, "fields": differences,
                })
            continue
        row = {column: candidate.get(column) for column in columns}
        insert_rows(db, "djmdCue", columns, [row.values()])
        cue_rows[cue_id] = row
        source_by_id[cue_id] = source
        recovered.append({"ID": cue_id, "source": source})

    active_cues = defaultdict(list)
    for row in cue_rows.values():
        if not row.get("rb_local_deleted"):
            active_cues[str(row["ContentID"])].append(row)
    containers = tables.get("contentCue", {})
    repairs = []
    for fragment in containers.get("partial_rows", []):
        exact = recovered_fields(fragment)
        content_id = exact.get("ContentID")
        related = db.execute('SELECT created_at,updated_at FROM "djmdContent" WHERE ID=?', (content_id,)).fetchone()
        cues = active_cues[str(content_id)]
        entries = [{name: cue[name] for name in CUE_JSON_FIELDS if cue.get(name) is not None} for cue in cues]
        fields = {name: exact.get(name) for name in containers["columns"]}
        fields["Cues"] = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
        fields["rb_cue_count"] = len(entries)
        fields.update(rb_local_synced=0, usn=None)
        fill_timestamps(fields, related)
        insert_rows(db, "contentCue", containers["columns"], [fields.values()])
        detail = describe_repair(fragment, exact, fields)
        detail["missing_cues"] = max((exact.get("rb_cue_count") or 0) - len(entries), 0)
        repairs.append(detail)

    normalized = db.execute(
        'UPDATE "contentCue" SET Cues=coalesce(Cues,\'[]\'), rb_cue_count=json_array_length(coalesce(Cues,\'[]\')) '
        'WHERE Cues IS NULL OR rb_cue_count IS NOT json_array_length(Cues) RETURNING ID'
    ).fetchall()
    known_cues = tables.get("djmdCue", {}).get("partial_rows", [])
    return {
        "alternate_report": cue_snapshot.get("report") if cue_snapshot else None,
        "recovered_cues": recovered,
        "conflicts": conflicts,
        "resolved_cue_rowids": [row["rowid"] for row in known_cues if str(fragment_fields(row).get("ID")) in cue_rows],
        "reconstructed_containers": repairs,
        "normalized_container_ids": [row[0] for row in normalized],
    }


def create_history(db, local_usn):
    cursor = db.execute('SELECT * FROM "djmdHistory" WHERE Attribute=0 ORDER BY ID LIMIT 1')
    template = cursor.fetchone()
    if template is None:
        raise ValueError("Recover a djmdHistory row to use as a template for missing history entries")
    columns = [column[0] for column in cursor.description]
    parent = dict(zip(columns, template))
    ids = [str(row[0]) for row in db.execute('SELECT ID FROM "djmdHistory"')]
    next_id = max((int(value) for value in ids if value.isascii() and value.isdecimal()), default=0) + 1
    sequence = db.execute(
        'SELECT coalesce(max(Seq),0)+1 FROM "djmdHistory" WHERE ParentID IS ?', (parent.get("ParentID"),)
    ).fetchone()[0]
    parent.update(
        ID=str(next_id), UUID=str(uuid4()), Name="Recovered History (original grouping unknown)",
        Seq=sequence, DateCreated=SENTINEL_TIMESTAMP[:10], created_at=SENTINEL_TIMESTAMP,
        updated_at=SENTINEL_TIMESTAMP, rb_data_status=0, rb_local_data_status=0,
        rb_local_deleted=0, rb_local_synced=0, usn=None, rb_local_usn=local_usn,
    )
    insert_rows(db, "djmdHistory", columns, [[parent[column] for column in columns]])
    return parent


def repair_history(db, table):
    fragments = table["partial_rows"]
    if not fragments:
        return {"synthetic_history": None, "reconstructed_rows": []}
    exact_rows = [(fragment, recovered_fields(fragment)) for fragment in fragments]
    parents = {str(row[0]): row[1:] for row in db.execute('SELECT ID,created_at,updated_at FROM "djmdHistory"')}
    orders = defaultdict(set)
    for history_id, number in db.execute('SELECT HistoryID,TrackNo FROM "djmdSongHistory"'):
        if number and number > 0:
            orders[str(history_id)].add(number)
    next_order = {history_id: max(numbers) for history_id, numbers in orders.items()}
    for _, exact in exact_rows:
        history_id = str(exact.get("HistoryID"))
        number = exact.get("TrackNo")
        if number and number > 0:
            next_order[history_id] = max(next_order.get(history_id, 0), number)

    registry = db.execute(
        'SELECT int_1,created_at,updated_at FROM "agentRegistry" WHERE registry_id=\'localUpdateCount\''
    ).fetchone()
    if registry is None:
        raise ValueError("Rebuilding song history requires agentRegistry.localUpdateCount")
    recovered_usn = max(fields.get("rb_local_usn") or 0 for _, fields in exact_rows)
    local_usn = max(registry[0] or 0, maximum_local_usn(db), recovered_usn)
    synthetic_parent = None
    repairs = []
    for fragment, exact in exact_rows:
        fields = {name: exact.get(name) for name in table["columns"]}
        history_id = str(exact.get("HistoryID"))
        related = parents.get(history_id)
        if related is None:
            if synthetic_parent is None:
                local_usn += 1
                synthetic_parent = create_history(db, local_usn)
            history_id = synthetic_parent["ID"]
            fields["HistoryID"] = history_id
            fields["TrackNo"] = None
        order = fields.get("TrackNo")
        if not order or order <= 0 or order in orders[history_id]:
            order = next_order.get(history_id, 0) + 1
            next_order[history_id] = order
        orders[history_id].add(order)
        fields["TrackNo"] = order
        fields["UUID"] = fields.get("UUID") or str(uuid4())
        if fields.get("rb_local_usn") is None:
            local_usn += 1
            fields["rb_local_usn"] = local_usn
        fields.update(rb_local_synced=0, usn=None)
        fill_timestamps(fields, related)
        insert_rows(db, "djmdSongHistory", table["columns"], [fields.values()])
        repairs.append(describe_repair(fragment, exact, fields))

    updated = max(registry[1] or SENTINEL_TIMESTAMP, registry[2] or SENTINEL_TIMESTAMP)
    db.execute(
        'UPDATE "agentRegistry" SET int_1=?,updated_at=? WHERE registry_id=\'localUpdateCount\'',
        (local_usn, updated),
    )
    return {"synthetic_history": synthetic_parent, "reconstructed_rows": repairs}
