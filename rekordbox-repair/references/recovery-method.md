# Recovery guide

## Inspect the backup

- Inventory the databases, ZIPs, XML exports, logs, settings, and analysis files.
  Preserve any SQLite write-ahead log (`-wal`) alongside its database. If
  extraction skips a database with a nonempty WAL, checkpoint a disposable copy
  if it opens.
- Keep the `extract-databases` report. It maps source paths and ZIP members to
  copies deduplicated by SHA-256 and records size, modification time, and ZIP
  CRC when available. Check `skipped` for empty backups or unreadable archives.
- Use `analyze` to record SQLCipher and SQLite versions, schema root pages,
  integrity checks, and independent table and index scans.
  - If the schema fails to open, check the passphrase and SQLCipher settings.
    The schema pages may also be damaged. After the database opens,
    `cipher_integrity_check` can identify pages that fail authentication.
  - A readable covering index can supply IDs, relationships, or sync fields
    from a damaged table. If only an index is damaged, `rebuild` can recreate
    it from the readable table.
  - For manual SQL probes, open the source read-only. After a failed page read,
    use a fresh connection to avoid secondary errors.
- Use `compare-databases` to compare logical contents across snapshots.
  A digest from an interrupted table scan covers the rows read before the
  error. Use `--page N` to confirm identical damaged bytes across backups.

## Salvage rows

- Check `index_results` for usable covering indexes. `salvage` bisects failed
  batches by rowid and retries individual columns. A readable row with a
  damaged overflow page can still yield inline fields. `partial_rows` lists
  recovered `index_values` and `column_values`.
- Use `--rowid-limit TABLE=N` when covering indexes miss rows. Derive the bound
  from `sqlite_sequence`, a matching snapshot, an indexed maximum, or logs.
  The bound sets the search range. Use index entries or recovered columns to
  confirm the existence of rows listed in `unreadable_rowids`.
- Prefer exact values from surviving rows, independent indexes, and matching
  backups. Check track IDs and the intended recovery date before combining
  snapshots. Differences may reflect intentional deletions or playlist edits.
- Use `djmdContent.AnalysisDataPath` to locate ANLZ sidecars under
  `share/PIONEER/USBANLZ`. DAT, EXT, and 2EX files can retain beat grids,
  waveforms, or phrase data. Look in Rekordbox and rekordboxAgent logs for
  failing requests, content IDs, and when errors began.
- Use `compare-xml` for track ID differences and `xml-only-tracks` for playlist
  positions in the XML export. Compare against `djmdSongPlaylist` when
  restoring memberships.

## Rebuild the database

`rebuild` creates a new SQLCipher database from the source schema. It copies
readable tables, inserts replacement rows with foreign-key enforcement off,
then recreates indexes and checks the result before publishing. Use a
filesystem with hard-link support, such as APFS or NTFS, for extracted
snapshots and rebuilt databases.

- To supply a replacement row, edit a copy of the salvage JSON. Each entry
  in `full_rows` starts with a rowid followed by values in `columns` order.
  Use JSON `null` for SQL NULL and `{"$blob":"hex"}` for bytes.
- Record the source of replacement values and explain any synthetic fields or
  omissions in the case notes.
- For repairs to `contentCue`, `djmdCue`, or `djmdSongHistory`, see
  [cue and history repair](cue-and-history-repair.md).

## Check the result

- In the `verify` report, expect `integrity_check` and `quick_check` to return
  `["ok"]`, `cipher_integrity_check` and `foreign_key_check` to be empty,
  and applicable `rekordbox_checks` to be zero.
- Reconcile schema and table counts with the source and salvage reports.
  Review reconstructed values, conflicts, confirmed losses, and uncertain
  rowid ranges. Check whether missing track references also existed in the
  source, as deleted tracks can leave related rows behind.
- Gather companion files with `merge-support`. Before handoff, confirm that
  the database hash matches `verify` and that companion sizes and hashes match
  the merge report.
- Open a disposable copy with `pyrekordbox.Rekordbox6Database` for an independent
  load check when compatible. Test the copy offline in Rekordbox with Cloud
  Library Sync disabled.
- Before replacing the live library, stop Rekordbox and rekordboxAgent and
  back up the live files. On Windows, keep the separate `rekordbox6` settings
  directory when replacing `%APPDATA%\Pioneer\rekordbox`.
- Retain the original evidence until an independent backup contains the
  verified database, companion files, and recovery reports.

See the [pyrekordbox documentation](https://pyrekordbox.readthedocs.io/) for
file format details.
