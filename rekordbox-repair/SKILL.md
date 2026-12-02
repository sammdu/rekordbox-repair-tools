---
name: rekordbox-repair
description: Recover damaged Rekordbox 6/7 databases (master.db). Use to compare backups, salvage rows, rebuild a database, or verify a repair.
---

# Rekordbox Repair

Point `--project` at the directory containing this skill's `pyproject.toml`.
This example uses `/path/to/rekordbox-repair` as the skill path.

```sh
uv run --project /path/to/rekordbox-repair --locked --python 3.13 rekordbox-repair analyze master.db -o analysis.json
```

Use `--help` after a command for its arguments. Keep the original database,
accompanying WAL, and backups intact.

## Recover a database

1. Use `inventory` to identify inputs and `extract-databases` to copy
   databases out of ZIP backups. Check `sources` and `skipped` in the
   extraction report.
2. Run `analyze` to find damaged tables and indexes. Use `compare-databases`
   to compare snapshots before combining rows. Consult the
   [recovery guide](references/recovery-method.md#inspect-the-backup) for WAL
   handling and page checks.
3. Use `salvage` to recover complete rows and readable fields. Check
   `partial_rows` and `unreadable_rowids`. Set `--rowid-limit TABLE=N` when
   indexes miss rows and case evidence supports the bound.
4. Run `rebuild` to a new path. Pass replacement rows with `--salvage`.
   For `contentCue`, `djmdCue`, or `djmdSongHistory`, see
   [cue and history repair](references/cue-and-history-repair.md).
5. Run `verify` and reconcile table counts with the source and salvage reports.
   Report conflicts, reconstructed fields, confirmed losses, and rowid ranges
   with uncertain coverage. Follow the
   [application check](references/recovery-method.md#check-the-result) on a
   disposable copy.

Use `compare-xml` and `xml-only-tracks` when a collection XML export is
available. Use `inspect-analysis` for ANLZ tags and `merge-support` to gather
companion files for the rebuilt library.
