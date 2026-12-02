# Cue and history repair

Use this reference when salvage finds gaps in `djmdCue`, `contentCue`, or
`djmdSongHistory`. Choose flags based on the affected tables and available evidence.

## Cues

- `--repair-cues` prefers complete `djmdCue` rows from the primary database,
  then `--cue-salvage` rows from a matching snapshot, then cue objects in
  readable `contentCue.Cues` arrays. If the primary cue table is unreadable,
  supply its readable rows with `--salvage` and pass any extra rows separately
  with `--cue-salvage`.
- Check ANLZ `PCOB` and `PCO2` tags with `inspect-analysis`. For XML exports,
  look for `POSITION_MARK` entries. Empty or absent tags leave the original
  cue state unknown.
- Rebuild each partial container from the non-deleted cues recovered for its
  `ContentID`. Where the schema allows it, keep a known `ContentID` when the
  corresponding track row is missing.
  - Keep `Cues` as a JSON array. Use `[]` for an empty container and set
    `rb_cue_count` to the actual array length.
  - In the rebuild report, check `cue_repair.conflicts` for conflicting
    values and `missing_cues` on reconstructed containers for shortfalls
    against recovered counts.

## Play history

- `--repair-history` requires a salvage report containing `djmdSongHistory`.
  Keep recovered `HistoryID` and `TrackNo` values when the parent exists and
  the order is valid. Track numbers must be positive and unique within each
  history.
- Group rows with missing parents under a labeled recovered history. The
  tool uses a readable `djmdHistory` row with `Attribute=0` as a template
  and takes the next sibling `Seq`. Review the generated parent and order
  in `history_repair`.
- Keep recovered `rb_local_usn` values. Allocate missing values above the
  maximum of the registry counter, existing row USNs, and recovered row USNs.
  Update `agentRegistry.int_1` for `registry_id='localUpdateCount'` to cover
  the new values.

## Fields to review

- Keep exact UUIDs, status flags, and delete markers where available.
  Generate UUIDv4 values for new objects or required UUIDs missing from salvage.
- Fill required timestamps from the related track or history. Use
  `2000-01-01 00:00:00.000 +00:00` when the creation time is unavailable.
  Ensure `updated_at >= created_at`.
- Mark rebuilt cue containers and history rows with `rb_local_synced=0` and
  `usn=NULL`. Review `reconstructed_fields` alongside the salvage evidence.

When the primary salvage report covers the damaged tables and a matching
backup supplies extra cue rows, both repair modes can run together.

```sh
rekordbox-repair rebuild damaged.db repaired.db --salvage primary.json --repair-cues --cue-salvage alternate-cues.json --repair-history -o rebuild.json
```
