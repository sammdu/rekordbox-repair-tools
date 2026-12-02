---
name: rekordbox-repair
description: Recover damaged Rekordbox 6/7 databases (master.db). Use to compare backups, salvage rows, rebuild a database, or verify a repair.
---

# Rekordbox Repair

Run `uv run --project "<skill directory>" --locked --python 3.13 rekordbox-repair COMMAND`.
Use `COMMAND --help` for options. Read the
[recovery guide](references/recovery-method.md) for diagnosis, salvage, and verification.

- **Diagnose.** Keep evidence read-only. Use `inventory` and `extract-databases`
  for backups. Run `analyze` on each candidate database and
  `compare-databases` before combining snapshots.
- **Recover.** Prefer complete rows and retain field-level evidence for partial
  rows. Base rowid limits on case evidence. When `contentCue`, `djmdCue`, or
  `djmdSongHistory` is damaged, see [cue and history repair](references/cue-and-history-repair.md).
- **Validate.** Rebuild to a new path. Reconcile verification and counts with
  the evidence. Report conflicting values, reconstructed fields, and confirmed
  rows left unrecovered. Flag rowid ranges where coverage remains uncertain.
  Use a disposable copy for application testing with Cloud Library Sync disabled.
