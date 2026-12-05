---
name: Manage Sessions
description: List OpenCode sessions, delete selected ones, and sweep leftover files (orphan shell outputs, snapshot repos, prompt history)
---

Manage what OpenCode keeps on disk. Session transcripts live in one SQLite
database; tool outputs, snapshots and prompt history live beside it as files.

## Commands

Run with `python3`, from `scripts/sessions.py`.

### `list`

```sh
python3 scripts/sessions.py list          # table, newest activity first
python3 scripts/sessions.py list --json   # machine readable
```

Every session in every project, including children and archived. Columns:
index, open marker, title, directory, age, message count, child count.

`●` means **open** — the agent is running, or the session sits in a TUI tab.
Open sessions are not deletable: close them first. The session running this
script is always open, so it can never delete itself.

Tab state comes from `tabs.json`, which is only trusted while a TUI process
is alive; once the TUI dies or is removed, its last flush is ignored as
fossil state (reported as a note). Stale tab entries (a tab pointing at a
session that no longer exists) are reported separately and ignored; prune
them with `sweep --tabs`.

### `delete`

```sh
python3 scripts/sessions.py delete 3 7       # by index
python3 scripts/sessions.py delete ses_abc   # by id
python3 scripts/sessions.py delete 3 --dry-run
```

- Deletes a parent together with its children.
- Refuses any session that is open, or has an open descendant.
- Re-checks the running set immediately before each delete.
- Verifies afterwards that every deleted id — roots and children — is gone.
- `--dry-run` shows what would go without touching anything.

### `sweep`

```sh
python3 scripts/sessions.py sweep               # delete leftovers
python3 scripts/sessions.py sweep --dry-run     # report only
python3 scripts/sessions.py sweep --tabs        # also prune stale tab entries
python3 scripts/sessions.py sweep --prompts     # also clear prompt history
python3 scripts/sessions.py sweep --min-age 600 # protect files newer than 10m
```

Removes:

- `shell/<projectID>/*.out` files no `session_part` references anymore
- `snapshot/<projectID>/` repos whose project has no sessions left

`--min-age` (default 120 seconds) spares shell files modified more recently
than that — a live session may not have committed the part referencing a
fresh output file yet.

`--tabs` prunes `tabs.json` entries for sessions that no longer exist. It is
refused while a TUI is running: the TUI owns the file and would overwrite the
edit at its next flush. With no TUI alive, the prune is safe.

Reports (and with `--prompts`, clears) `prompt-history.jsonl`, and reports the
service log size.

## What `session delete` does not remove

`DELETE /api/session/{id}` cascades `session_message`, `session_part` and
`blob_ref`, and takes child sessions with it. It does not touch:

| Leftover | Why |
| --- | --- |
| `shell/*.out` | keyed per project, not per session |
| `snapshot/` | git objects for revert/diff, per project |
| `prompt-history.jsonl` | last 50 prompts, global |
| `log/opencode.log` | append-only service log |
| WAL frames | deleted rows stay recoverable until checkpoint |
| `blob` rows | content-addressed; can outlive their last `blob_ref` |

Purge deleted content from the database with:

```sh
sqlite3 ~/.local/share/opencode/opencode.db \
  "PRAGMA secure_delete=ON; PRAGMA wal_checkpoint(TRUNCATE); VACUUM;"
```

Run this online. `opencode service stop` also kills the session running it.
