---
schema: 1
type: chore
scope: 486-raw-sql-reads
date: 2026-09-23
title: Wave 1, Phase 2: no SQL runs outside `db/` (#486)
---
Every read in `src/hallucinote` now goes through `db/queries.py`, the read surface most
of the package already imported. Eight sites had been duplicating an existing function,
two of them the envelope-planner JOIN that `get_device_parent_chain` was written to
replace. The rest got new functions, each moving its SQL verbatim, so they return the
same rows in the same order. Three commits land it, so a bisect stays useful: the pure
substitutions, then the new functions, then the one behaviour change.

That change: `song-context --track` looked a track name up across every song in the DB
and took the first row, so a same-named track in another song could win. It now resolves
within the song named for the DB's directory, or else the DB's only song. When neither
settles it, it refuses and points at `--track-id`.

`tests/preferences/test_no_raw_sql_outside_db.py` closes the class. It walks the AST and
fails on any SQL call outside `db/` that no named exemption covers, and on an exemption
that no longer matches anything. There are three exemptions, each carrying its reason in
the test. The first is `markdown_refs`' projection rebuild, which is admitted for literal
writes only, so a read added there still fails. The second is `paths.song_dir_for_conn`'s
`PRAGMA`, because `paths.py` must import without `db/`. The third is
`sample_lens.constant_meter_rows`, which reads no database. The issue expected only the
first. The inventory had also grown from the issue's 22 sites to 32 by the time this ran.

The preferences norm and `data-model.md` § Direction now carry the read half with its own
reason: one place to find, fix and scope a query. The write half is unchanged.

## Consumer note
none: migrated from the legacy change log, which held no consumer note; replace this line with the note if consumers need one
