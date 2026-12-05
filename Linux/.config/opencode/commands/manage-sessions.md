---
description: List all OpenCode sessions, pick which ones to delete, then delete them
subagent: false
---

Manage OpenCode sessions with the manage-sessions skill.

Script: `~/.config/opencode/skills/manage-sessions/scripts/sessions.py`
(run every invocation as `python3 <script> …`)

1. Run `list` and show the table to the user exactly as it is printed.
   Explain that `●` marks a session that is open in a tab or running, and that
   marked rows cannot be deleted.
2. If $ARGUMENTS contains indices or session ids, skip step 3 and use those.
3. Otherwise ask with the `question` tool, `multiple: true`. One choice per
   **unmarked** row: label `N. <title>`, description `<directory> · <age> ·
   <msgs> messages`. If there are more than 20 unmarked rows, ask in batches
   of 20. Offer no marked row. Delete nothing before the user answers.
   If there are no unmarked rows, don't ask: tell the user every session is
   open and what to close to make one deletable.
4. Run `delete` with the indices the user picked. If the user picked nothing,
   skip the delete and go straight to the sweep.
5. Run `sweep --tabs` to clear leftover files (stale tab entries are pruned
   when no TUI is running).
6. Report what was deleted and what the sweep removed, then run `list` once
   more to confirm the database state.