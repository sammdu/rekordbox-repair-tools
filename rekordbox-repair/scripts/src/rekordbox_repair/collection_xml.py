from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlparse

import yaml

from .sqlcipher import connect


def compare_xml_database(xml_path: Path, database: Path, key: str) -> dict:
    collection = ET.parse(xml_path).getroot().find("COLLECTION")
    if collection is None:
        raise ValueError("Missing COLLECTION in the Rekordbox XML export")
    xml_ids = {item.attrib["TrackID"] for item in collection if "TrackID" in item.attrib}
    with closing(connect(database, key)) as db:
        rows = db.execute("SELECT ID,rb_local_deleted FROM djmdContent").fetchall()
    db_ids = {str(row[0]) for row in rows}
    return {
        "xml_tracks": len(xml_ids), "database_tracks": len(db_ids),
        "intersection": len(xml_ids & db_ids),
        "xml_only": sorted(xml_ids - db_ids), "database_only": sorted(db_ids - xml_ids),
        "database_deleted_counts": dict(Counter(str(row[1]) for row in rows)),
    }


class IndentedSafeDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def parse_number(value, convert):
    if not value:
        return None
    try:
        return convert(value)
    except ValueError:
        return value


def local_path(uri):
    if not uri:
        return None
    parsed = urlparse(uri)
    path = unquote(parsed.path)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return str(PureWindowsPath(f"//{parsed.netloc}{path}"))
    if len(path) >= 3 and path[0] == "/" and path[2] == ":":
        return str(PureWindowsPath(path[1:]))
    return path


def track_metadata(track_id, item):
    fields = {
        "track_id": track_id, "title": item.get("Name"),
        "artist": item.get("Artist"), "album": item.get("Album"),
        "composer": item.get("Composer"), "remixer": item.get("Remixer"),
        "genre": item.get("Genre"), "grouping": item.get("Grouping"),
        "label": item.get("Label"), "mix": item.get("Mix"),
        "key": item.get("Tonality"), "bpm": parse_number(item.get("AverageBpm"), float),
        "year": parse_number(item.get("Year"), int), "date_added": item.get("DateAdded"),
        "duration_seconds": parse_number(item.get("TotalTime"), int),
        "play_count": parse_number(item.get("PlayCount"), int),
        "rating": parse_number(item.get("Rating"), int), "comments": item.get("Comments"),
        "file_kind": item.get("Kind"), "file_size_bytes": parse_number(item.get("Size"), int),
        "bit_rate_kbps": parse_number(item.get("BitRate"), int),
        "sample_rate_hz": parse_number(item.get("SampleRate"), int),
        "location_path": local_path(item.get("Location")), "location_uri": item.get("Location"),
    }
    return {name: value for name, value in fields.items() if value not in (None, "")}


def playlist_memberships(playlists):
    found = defaultdict(list)
    playlist_count = 0

    def visit(node, ancestors, *, omit_name=False):
        nonlocal playlist_count
        path = ancestors if omit_name else ancestors + [node.get("Name", "")]
        if node.get("Type") == "1":
            playlist_count += 1
            for position, child in enumerate(node.findall("TRACK"), 1):
                found[child.attrib["Key"]].append((path, position))
        else:
            for child in node.findall("NODE"):
                visit(child, path)

    root = playlists.find("NODE")
    if root is not None:
        visit(root, [], omit_name=root.get("Name") == "ROOT" and root.get("Type") != "1")
    return found, playlist_count


def add_playlist_entry(tree, path, record):
    for component in path:
        tree = tree.setdefault(component, {})
    title = record.get("title") or f"track_id:{record['track_id']}"
    tree.setdefault(title, []).append(record)


def sort_track_tree(value):
    if isinstance(value, dict):
        return {key: sort_track_tree(child) for key, child in sorted(value.items(), key=lambda item: item[0].casefold())}
    return sorted(value, key=lambda row: (row.get("playlist_position", 0), (row.get("artist") or "").casefold(), row["track_id"]))


def xml_only_tracks_report(xml_path: Path, database: Path, key: str) -> str:
    document = ET.parse(xml_path).getroot()
    collection = document.find("COLLECTION")
    playlists = document.find("PLAYLISTS")
    if collection is None or playlists is None:
        raise ValueError("XML must contain COLLECTION and PLAYLISTS")
    tracks = {item.attrib["TrackID"]: item.attrib for item in collection.findall("TRACK")}
    memberships, playlist_count = playlist_memberships(playlists)
    with closing(connect(database, key)) as db:
        database_ids = {str(row[0]) for row in db.execute("SELECT ID FROM djmdContent")}
    missing = set(tracks) - database_ids
    hierarchy = {}
    unfiled = {}
    occurrences = 0
    with_playlists = 0
    for track_id in sorted(missing):
        metadata = track_metadata(track_id, tracks[track_id])
        locations = memberships.get(track_id, [])
        if locations:
            with_playlists += 1
            occurrences += len(locations)
            for path, position in locations:
                record = {"playlist_position": position}
                record.update(metadata)
                add_playlist_entry(hierarchy, path, record)
        else:
            add_playlist_entry(unfiled, (), metadata)
    payload = {
        "format_version": 2,
        "description": "Tracks found only in the XML export. Some may have been deleted intentionally.",
        "sources": {"xml": str(xml_path.resolve()), "database": str(database.resolve())},
        "comparison": {
            "xml_tracks": len(tracks), "database_tracks": len(database_ids),
            "shared_tracks": len(set(tracks) & database_ids), "xml_only_tracks": len(missing),
            "database_only_tracks": len(database_ids - set(tracks)),
        },
        "organization": {
            "xml_playlists": playlist_count, "xml_only_tracks_in_playlists": with_playlists,
            "xml_only_tracks_unfiled": len(missing) - with_playlists,
            "playlist_occurrences": occurrences, "playlist_positions_are_one_based": True,
        },
        "playlists": sort_track_tree(hierarchy), "unfiled_tracks": sort_track_tree(unfiled),
    }
    data = yaml.dump(payload, Dumper=IndentedSafeDumper, allow_unicode=True, sort_keys=False, width=120)
    if yaml.safe_load(data) != payload:
        raise ValueError("YAML round-trip validation failed")
    return data
