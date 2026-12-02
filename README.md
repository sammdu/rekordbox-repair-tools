# Rekordbox Repair

Recover track details, playlists, cues, and play history from a damaged
Rekordbox 6/7 database (`master.db`).

## Quick start

Open Terminal on macOS or PowerShell on Windows in the folder with the
launchers. The tool uses [uv](https://docs.astral.sh/uv/getting-started/installation/).

- **macOS or Linux.** `./rekordbox-repair.sh analyze work/master.db -o work/analysis.json`
- **Windows.** `.\rekordbox-repair.cmd analyze work/master.db -o work/analysis.json`

The examples below use `./rekordbox-repair.sh` and `work/master.db`. On Windows,
use `.\rekordbox-repair.cmd` with the same arguments.

> See [where to find `master.db` or how to extract it from a ZIP](#get-a-copy-of-the-database).

## How recovery works

- Start with a copy of `master.db`. Use `extract-databases` if you have a ZIP
  backup.
- Run `analyze` to find damaged tables. Use `salvage` to recover what can still
  be read, such as track details, playlist entries, cues, and play history.
- Repair the database with `rebuild`. Use `verify` to check the repaired copy.

## Usage

```text
./rekordbox-repair.sh [--key KEY | --key-file FILE] COMMAND [ARGS]
```

Use `-o FILE` to save a report. Run the launcher with `--help` to list commands,
or add `--help` after a command to see its options.

## Get a copy of the database

You can follow the examples by keeping your case files in `work/`.
Use your own paths if your files are elsewhere.

### From your Rekordbox library

1. Open the library folder.
    - **Windows.** Paste `%APPDATA%\Pioneer\rekordbox` into File Explorer's
      address bar.
    - **macOS.** In Finder, press Shift+Command+G and enter
      `~/Library/Pioneer/rekordbox`.
2. If you moved the database, check **Preferences > Advanced > Database >
   Database management** for the drive in use.
3. Quit Rekordbox and rekordboxAgent, then copy `master.db` to `work/`. Keep any
   accompanying `master.db-wal` and `master.db-shm` files with the copy. If you
   find a write-ahead log (`-wal`), see the [recovery guide](rekordbox-repair/references/recovery-method.md#inspect-the-backup).

[Rekordbox folder locations](https://rekordbox.com/en/support/faq/installation-5/) ·
[Database management](https://cdn.rekordbox.com/files/20250313121537/rekordbox7.1.0_manual_EN.pdf#page=239)

### From a ZIP backup

Copy the ZIP to `work/backup.zip` and extract the database copies.

```sh
./rekordbox-repair.sh extract-databases work/backup.zip work/extracted -o work/extracted.json
```

- **One database.** Copy the `.db` file in `work/extracted/` to `work/master.db`.
- **Several databases.** Open `work/extracted.json` in a text editor. Under
  `sources`, use `source` and `modified` to find the backup you want. Match
  the filename at the end of `snapshot` to a file in `work/extracted/`. Copy
  it to `work/master.db`.
- **No databases.** Check `skipped` in the report for unreadable archives or
  database files the tool could not extract.

## Recover library data

Use the [quick start command](#quick-start) to create `work/analysis.json`.
Run `salvage` to save readable data from damaged tables.

```sh
./rekordbox-repair.sh salvage work/master.db -o work/salvage.json
```

- `work/analysis.json` lists unreadable tables and indexes.
- In `work/salvage.json`, check `partial_rows` for database rows with missing
  fields. The [recovery guide](rekordbox-repair/references/recovery-method.md)
  shows how to recover more data from backups and repair cues or play history.

## Repair and verify the database

```sh
./rekordbox-repair.sh rebuild work/master.db work/rebuilt.db --salvage work/salvage.json -o work/rebuild.json
./rekordbox-repair.sh verify work/rebuilt.db -o work/verification.json
```

- Review `work/rebuild.json` for gaps in the recovered data.
- Look for `"passed": true` in `work/verification.json`. Follow the
  [handoff steps](rekordbox-repair/references/recovery-method.md#check-the-result)
  to test the database in Rekordbox before replacing your library.

## More commands

### List backup files and compare databases

```sh
./rekordbox-repair.sh inventory work/backup.zip -o work/inventory.json
./rekordbox-repair.sh compare-databases work/master.db work/older/master.db -o work/comparison.json
```

`inventory` lists files in the backup. `compare-databases` identifies tables
that differ between the two copies.

### Find tracks in an XML export

```sh
./rekordbox-repair.sh compare-xml work/collection.xml work/rebuilt.db
./rekordbox-repair.sh xml-only-tracks work/collection.xml work/rebuilt.db -o work/xml-only.yaml
```

`compare-xml` compares track IDs. `work/xml-only.yaml` lists tracks found only
in the XML export, grouped by playlist.

### Inspect analysis files and collect companion files

```sh
./rekordbox-repair.sh inspect-analysis work/backup.zip -o work/analysis-files.json
./rekordbox-repair.sh merge-support work/backup.zip work/companion -o work/companion.json
```

`inspect-analysis` reports ANLZ tags and cue counts. `merge-support` gathers
the newest copies of accompanying files, such as files under `share/`.

## Agent Skills

Copy or link the [`rekordbox-repair/` folder](rekordbox-repair/) into your
agent's skills directory. Give the agent the path to a copied database or ZIP
backup. See [SKILL.md](rekordbox-repair/SKILL.md).

> Use the `rekordbox-repair` skill on `work/backup.zip`. Repair the database, put
> the repaired copy at `work/rebuilt.db`, and point out any gaps in the recovery.

## References

### Dependencies

- [sqlcipher3-wheels](https://pypi.org/project/sqlcipher3-wheels/) for processing encrypted SQLite databases.
- [pyrekordbox](https://pyrekordbox.readthedocs.io/) for processing Rekordbox analysis files.
- [PyYAML](https://pyyaml.org/) for processing yaml files.

### Content

- [Project source on GitHub](https://github.com/sammdu/rekordbox-repair-tools)
- [Pioneer DeviceSQL and ANLZ format notes](https://github.com/morizkraemer/fourfour/blob/master/pioneer-usb-writer/reference-code/PIONEER.md) ([Web Archive](https://web.archive.org/web/20261202032145/https://github.com/morizkraemer/fourfour/blob/master/pioneer-usb-writer/reference-code/PIONEER.md))
- [Rekordbox OneLibrary and Device Library Plus encryption notes](https://gist.github.com/0xdevalias/b803476793b56f7c45e6361799168eb0) ([Web Archive](https://web.archive.org/web/20261202032340/https://gist.github.com/0xdevalias/b803476793b56f7c45e6361799168eb0))
