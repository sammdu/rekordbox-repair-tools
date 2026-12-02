import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

import yaml

from rekordbox_repair.files import sha256
from rekordbox_repair.sqlcipher import connect


DATE = "2020-01-01 00:00:00.000 +00:00"
FIXTURE_KEY = "fixture passphrase"


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="rekordbox test ")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / "master.db"
        self.command = shutil.which("rekordbox-repair")
        self.assertIsNotNone(self.command)

    def run_cli(self, *arguments, status=0):
        options = [] if arguments[0] in {"--key", "--key-file"} else ["--key", FIXTURE_KEY]
        command = [self.command] + options + list(arguments)
        result = subprocess.run(command, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout

    def test_encrypted_page_damage(self):
        with closing(connect(self.database, FIXTURE_KEY, readonly=False)) as db:
            db.executescript(
                "CREATE TABLE tracks(ID TEXT PRIMARY KEY, payload BLOB);"
                "CREATE INDEX by_id ON tracks(ID);"
            )
            db.execute("INSERT INTO tracks VALUES (?,?)", ("track", b"\x00\xff"))
            db.commit()
            page = db.execute("SELECT rootpage FROM sqlite_schema WHERE name='tracks'").fetchone()[0]
            page_size = int(db.execute("PRAGMA cipher_page_size").fetchone()[0])
        backup = self.directory / "backup"
        backup.mkdir()
        healthy = backup / "master.db"
        shutil.copyfile(self.database, healthy)
        position = (page - 1) * page_size + 32
        with self.database.open("r+b") as file:
            file.seek(position)
            value = file.read(1)[0]
            file.seek(position)
            file.write(bytes([value ^ 1]))
        damaged_hash = sha256(self.database)

        report = json.loads(self.run_cli("analyze", self.database))
        self.assertEqual(report["summary"]["unreadable_tables"], ["tracks"])
        self.assertTrue(report["checks"]["cipher"]["rows"])
        fragments = json.loads(self.run_cli("salvage", self.database, "--table", "tracks"))["tables"]["tracks"]
        self.assertEqual(fragments["partial_rows"][0]["index_values"], {"ID": "track"})

        salvage = self.directory / "healthy.json"
        self.run_cli("salvage", healthy, "--table", "tracks", "-o", salvage)
        rows = json.loads(salvage.read_text(encoding="utf-8"))["tables"]["tracks"]["full_rows"]
        self.assertEqual(rows, [[1, "track", {"$blob": "00ff"}]])
        rebuilt = self.directory / "rebuilt.db"
        self.run_cli("rebuild", self.database, rebuilt, "--salvage", salvage)
        self.assertTrue(json.loads(self.run_cli("verify", rebuilt))["passed"])
        with closing(connect(rebuilt, FIXTURE_KEY)) as db:
            self.assertEqual(db.execute("SELECT payload FROM tracks").fetchone()[0], b"\x00\xff")
        comparison = json.loads(self.run_cli("compare-databases", healthy, self.database, "--page", str(page)))
        self.assertEqual(comparison["different"], ["tracks"])
        self.assertEqual(len(comparison["raw_pages"]), 2)
        self.assertEqual(sha256(self.database), damaged_hash)
        self.run_cli("rebuild", self.database, rebuilt, "--salvage", salvage, status=1)
        self.run_cli("--key", "wrong", "analyze", healthy, status=1)

    def test_key_override(self):
        key = "case passphrase with a 'quote'"
        with closing(connect(self.database, key, readonly=False)) as db:
            db.executescript("CREATE TABLE tracks(ID TEXT PRIMARY KEY);")
        path = self.directory / "case key.txt"
        path.write_bytes((key + "\r\n").encode("utf-8-sig"))
        for flag, value in (("--key", key), ("--key-file", path)):
            with self.subTest(flag=flag):
                self.assertTrue(json.loads(self.run_cli(flag, value, "verify", self.database))["passed"])
        self.run_cli("--key", key, "--key-file", path, "verify", self.database, status=2)

    def test_cue_and_history_rebuild(self):
        schema = """
        CREATE TABLE djmdContent(ID TEXT PRIMARY KEY, created_at TEXT, updated_at TEXT, rb_local_deleted INTEGER);
        CREATE TABLE djmdCue(ID TEXT PRIMARY KEY, ContentID TEXT REFERENCES djmdContent(ID), InMsec INTEGER,
                             rb_local_deleted INTEGER);
        CREATE TABLE contentCue(ID TEXT PRIMARY KEY, ContentID TEXT, Cues TEXT,
                                rb_cue_count INTEGER, created_at TEXT, updated_at TEXT, rb_local_synced INTEGER,
                                usn INTEGER);
        CREATE TABLE djmdHistory(ID TEXT PRIMARY KEY, Attribute INTEGER, ParentID TEXT, Seq INTEGER, Name TEXT,
                                 UUID TEXT, DateCreated TEXT, created_at TEXT, updated_at TEXT, rb_local_usn INTEGER);
        CREATE TABLE djmdSongHistory(ID TEXT PRIMARY KEY, HistoryID TEXT REFERENCES djmdHistory(ID), ContentID TEXT,
                                     TrackNo INTEGER, UUID TEXT, created_at TEXT, updated_at TEXT,
                                     rb_local_usn INTEGER, rb_local_synced INTEGER, usn INTEGER);
        CREATE TABLE agentRegistry(registry_id TEXT PRIMARY KEY, int_1 INTEGER, created_at TEXT, updated_at TEXT);
        """
        with closing(connect(self.database, FIXTURE_KEY, readonly=False)) as db:
            db.executescript(schema)
            db.executemany("INSERT INTO djmdContent VALUES (?,?,?,0)", [("1", DATE, DATE), ("2", DATE, DATE)])
            db.executemany("INSERT INTO djmdCue VALUES (?,?,?,0)", [("1", "1", 100), ("2", "2", 200), ("3", "2", 300)])
            cue = json.dumps([{"ID": "1", "ContentID": "1", "InMsec": 100}])
            db.execute("INSERT INTO contentCue VALUES ('1','1',?,1,?,?,0,NULL)", (cue, DATE, DATE))
            db.execute("INSERT INTO contentCue VALUES ('2','2','[]',0,?,?,0,NULL)", (DATE, DATE))
            db.execute("INSERT INTO contentCue VALUES ('3','missing','[]',0,?,?,0,NULL)", (DATE, DATE))
            db.execute("INSERT INTO djmdHistory VALUES ('9',0,NULL,1,'History','uuid','2020-01-01',?,?,7)", (DATE, DATE))
            db.execute("INSERT INTO djmdSongHistory VALUES ('3','9','2',1,'uuid',?,?,8,0,NULL)", (DATE, DATE))
            db.execute("INSERT INTO agentRegistry VALUES ('localUpdateCount',9,?,?)", (DATE, DATE))
            db.commit()

        saved = json.loads(self.run_cli(
            "salvage", self.database, "--table", "contentCue", "--table", "djmdCue", "--table", "djmdSongHistory",
        ))
        alternate = self.directory / "alternate.json"
        cues = saved["tables"]["djmdCue"]
        alternate_table = dict(cues)
        alternate_table["full_rows"] = [cues["full_rows"][-1]]
        alternate_cues = {"database": saved["database"], "tables": {"djmdCue": alternate_table}}
        alternate.write_text(json.dumps(alternate_cues), encoding="utf-8")
        cues["full_rows"] = [cues["full_rows"][1]]
        for name, fields in [
            ("contentCue", {"ID": "3", "ContentID": "missing", "rb_cue_count": 0}),
            ("contentCue", {"ID": "2", "ContentID": "2", "rb_cue_count": 3}),
            ("djmdSongHistory", {"ID": "3", "ContentID": "2"}),
        ]:
            table = saved["tables"][name]
            rowid = table["full_rows"].pop()[0]
            table["partial_rows"].append({"rowid": rowid, "index_values": fields, "column_values": {}})
        primary = self.directory / "salvage.json"
        primary.write_text(json.dumps(saved), encoding="utf-8")
        rebuilt = self.directory / "rebuilt.db"
        report = json.loads(self.run_cli(
            "rebuild", self.database, rebuilt, "--salvage", primary,
            "--repair-cues", "--cue-salvage", alternate, "--repair-history",
        ))
        self.assertEqual(report["verification"]["table_counts"]["djmdCue"], 3)
        containers = {row["ID"]: row for row in report["cue_repair"]["reconstructed_containers"]}
        self.assertEqual(containers["2"]["missing_cues"], 1)
        self.assertEqual(report["verification"]["local_usn"], {"registry": 11, "maximum_row_value": 11})
        with closing(connect(rebuilt, FIXTURE_KEY)) as db:
            self.assertEqual(db.execute("SELECT HistoryID,TrackNo FROM djmdSongHistory").fetchone(), ("10", 1))
            missing = db.execute("SELECT ContentID,created_at FROM contentCue WHERE ID='3'").fetchone()
            self.assertEqual(missing, ("missing", "2000-01-01 00:00:00.000 +00:00"))

    def test_backup_xml_and_companion_files(self):
        with closing(connect(self.database, FIXTURE_KEY, readonly=False)) as db:
            db.executescript("CREATE TABLE djmdContent(ID TEXT PRIMARY KEY, rb_local_deleted INTEGER);")
        backup = self.directory / "backup.ZIP"
        with zipfile.ZipFile(backup, "w") as archive:
            archive.write(self.database, "Rekordbox/master.db")
            archive.write(self.database, "old/master-copy.db")
            archive.writestr("Rekordbox/master.backup.db", b"")
            archive.writestr("Rekordbox/share/analysis.DAT", b"invalid")
            archive.writestr("../rekordbox/share/escape.DAT", b"invalid")
        self.assertEqual(json.loads(self.run_cli("inventory", backup))["summary"]["archives"], 1)
        extracted = self.directory / "chosen snapshot folder"
        result = json.loads(self.run_cli("extract-databases", backup, extracted))
        self.assertEqual(result["unique_snapshots"], 1)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(len(list(extracted.iterdir())), 1)
        destination = self.directory / "chosen support folder"
        support = json.loads(self.run_cli("merge-support", backup, destination))
        self.assertEqual(support["total_files"], 1)
        self.assertEqual(support["files"][0]["sha256"], sha256(destination / "share" / "analysis.DAT"))
        inspected = json.loads(self.run_cli("inspect-analysis", destination))
        self.assertEqual(inspected["summary"]["parse_errors"], 1)

        xml = self.directory / "export.xml"
        xml.write_text("""
        <DJ_PLAYLISTS>
          <COLLECTION>
            <TRACK TrackID="1" Name="Mac" Location="file://localhost/Users/test/A%20B.mp3" />
            <TRACK TrackID="2" Name="Windows" Location="file://localhost/C:/Music/A%20B.mp3" />
          </COLLECTION>
          <PLAYLISTS><NODE Name="ROOT" Type="0"><NODE Name="List" Type="1">
            <TRACK Key="1" /><TRACK Key="2" /><TRACK Key="1" />
          </NODE><NODE Name="ROOT" Type="0"><NODE Name="Nested" Type="1">
            <TRACK Key="1" />
          </NODE></NODE></NODE></PLAYLISTS>
        </DJ_PLAYLISTS>
        """, encoding="utf-8")
        report = yaml.safe_load(self.run_cli("xml-only-tracks", xml, self.database))
        playlist = report["playlists"]["List"]
        self.assertEqual([track["playlist_position"] for track in playlist["Mac"]], [1, 3])
        self.assertEqual(playlist["Mac"][0]["location_path"], "/Users/test/A B.mp3")
        self.assertEqual(playlist["Windows"][0]["location_path"], r"C:\Music\A B.mp3")
        self.assertEqual(report["playlists"]["ROOT"]["Nested"]["Mac"][0]["track_id"], "1")
