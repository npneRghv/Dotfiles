#!/usr/bin/env python3
"""Manage OpenCode sessions: list, delete, sweep leftovers.

Sources of truth
  session_v2 / session_message  ~/.local/share/opencode/opencode.db  (read-only)
  running sessions              GET /api/session/active
  open TUI tabs                 ~/.local/state/opencode/latest/tui/tabs.json
  leftover artifacts            ~/.local/share/opencode/{shell,snapshot}

A session marked OPEN (running, or sitting in a TUI tab) is not deletable:
close it first. The session running this script is always OPEN, so it can
never delete itself.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
DATA = HOME / ".local" / "share" / "opencode"
DB = DATA / "opencode.db"
SHELL = DATA / "shell"
SNAPSHOT = DATA / "snapshot"
LOG = DATA / "log" / "opencode.log"
STATE = HOME / ".local" / "state" / "opencode"
TABS = STATE / "latest" / "tui" / "tabs.json"
PROMPTS = STATE / "prompt-history.jsonl"

MARKER = "●"  # open: running or has a TUI tab


# --------------------------------------------------------------------------
# data access
# --------------------------------------------------------------------------


def db() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def load_sessions() -> list[dict]:
    """Every session in every project, newest activity first."""
    con = db()
    rows = con.execute(
        """
        select s.id, s.title, s.directory, s.parent_id, s.project_id,
               s.time_created, s.time_updated, s.time_archived, s.cost,
               (select count(*) from session_message m
                 where m.session_id = s.id) as msgs
        from session_v2 s
        -- ordered by creation, which never changes: a live session keeps
        -- bumping time_updated, and indices must stay stable between list
        -- and delete
        order by s.time_created desc, s.id
        """
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


def tab_sessions() -> set[str]:
    """session ids sitting in a TUI tab — every cwd scope plus the global
    scope, so a session can never be called deletable while a tab still
    shows it."""
    try:
        data = json.loads(TABS.read_text())
    except (OSError, ValueError):
        return set()
    out: set[str] = set()
    scopes = [data.get("global") or {}, *(data.get("cwd") or {}).values()]
    for info in scopes:
        for tab in (info or {}).get("tabs") or []:
            sid = tab.get("sessionID")
            if sid:
                out.add(sid)
    return out


def active_sessions() -> set[str]:
    """session ids whose agent is executing right now."""
    try:
        r = subprocess.run(
            ["opencode", "api", "get", "/api/session/active"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        data = json.loads(r.stdout).get("data") or {}
        if isinstance(data, dict):
            return set(data.keys())
        if isinstance(data, list):  # defensive: list of session objects
            return {
                str(e.get("id") or e.get("sessionID"))
                for e in data
                if isinstance(e, dict)
            }
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return set()


def tui_running() -> bool:
    """True when an opencode process is attached to a terminal.

    tabs.json is persistent state, not runtime state: a TUI that dies (or
    is uninstalled) leaves its last flush behind, and those fossil entries
    would otherwise block deletions forever. Only trust them while a TUI
    is actually alive."""
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            cmd = (proc / "cmdline").read_bytes().decode(errors="replace")
            # /proc/<pid>/stat: after the comm field comes
            # state ppid pgrp session tty_nr ...
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            tty_nr = int(fields[4])
        except (OSError, ValueError, IndexError):
            continue
        if tty_nr and "opencode" in cmd:
            return True
    return False


def short(path: str, width: int = 30) -> str:
    p = path.replace(str(HOME), "~") if path else "?"
    return p if len(p) <= width else p[: width - 1] + "…"


def age(ts: int | None) -> str:
    if not ts:
        return "?"
    d = time.time() - ts / 1000
    for unit, sec in (("d", 86400), ("h", 3600), ("m", 60)):
        if d >= sec:
            return f"{int(d // sec)}{unit}"
    return f"{int(d)}s"


def human(n: int) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.0f}T"


def descendants(sessions: list[dict], sid: str) -> list[dict]:
    out, stack = [], [sid]
    while stack:
        cur = stack.pop()
        out.extend(c for c in sessions if c["parent_id"] == cur)
        stack.extend(c["id"] for c in sessions if c["parent_id"] == cur)
    return out


# --------------------------------------------------------------------------
# list
# --------------------------------------------------------------------------


def build_rows() -> tuple[list[dict], set[str], set[str], bool]:
    sessions = load_sessions()
    tabs = tab_sessions()
    active = active_sessions()
    # tabs.json only counts while the TUI that wrote it is alive
    tui_alive = tui_running()
    open_ids = (tabs if tui_alive else set()) | active
    for s in sessions:
        s["open"] = s["id"] in open_ids
        s["state"] = "running" if s["id"] in active else ("open" if s["open"] else "closed")
        s["children"] = sum(1 for c in sessions if c["parent_id"] == s["id"])
    # drop tab entries whose session no longer exists (stale tabs)
    live = {s["id"] for s in sessions}
    stale = {sid for sid in tabs if sid not in live}
    # tab state on disk with no TUI alive: fossil, ignored above
    fossil = bool(tabs) and not tui_alive
    return sessions, open_ids, stale, fossil


def cmd_list(args: argparse.Namespace) -> int:
    sessions, open_ids, stale, fossil = build_rows()
    if args.json:
        print(
            json.dumps(
                {
                    "sessions": [
                        {
                            "index": i + 1,
                            "id": s["id"],
                            "title": s["title"],
                            "directory": s["directory"],
                            "state": s["state"],
                            "open": s["open"],
                            "messages": s["msgs"],
                            "children": s["children"],
                            "archived": bool(s["time_archived"]),
                            "created": age(s["time_created"]),
                            "updated": age(s["time_updated"]),
                        }
                        for i, s in enumerate(sessions)
                    ],
                    "stale_tabs": sorted(stale),
                    "tabs_ignored": fossil,
                },
                indent=2,
            )
        )
        return 0

    if not sessions:
        print("No sessions in the database.")
        return 0

    print(
        f"{'#':>3}  {MARKER:<1}  {'TITLE':<34} {'DIRECTORY':<30} "
        f"{'CREATED':>7} {'UPDATED':>7} {'MSGS':>6} {'KID':>4}"
    )
    print(
        f"{'--':>3}  {'-':<1}  {'-' * 34} {'-' * 30} "
        f"{'-' * 7} {'-' * 7} {'-' * 6} {'-' * 4}"
    )
    for i, s in enumerate(sessions):
        mark = MARKER if s["open"] else " "
        kid = f"↳{s['children']}" if s["parent_id"] else (str(s["children"]) or "")
        title = (s["title"] or "(untitled)")[:34]
        archived = " A" if s["time_archived"] else ""
        print(
            f"{i + 1:>3}  {mark:<1}  {title:<34} {short(s['directory']):<30} "
            f"{age(s['time_created']):>7} {age(s['time_updated']):>7} "
            f"{s['msgs']:>6} {kid:>4}{archived}"
        )

    n_open = sum(1 for s in sessions if s["open"])
    print()
    print(
        f"{len(sessions)} session(s), {n_open} open ({MARKER}), "
        f"{len(sessions) - n_open} deletable."
    )
    if stale:
        word = "entry" if len(stale) == 1 else "entries"
        print(f"{len(stale)} stale tab {word}: " + ", ".join(sorted(stale)[:3]))
    if fossil:
        print("note: tabs.json holds tab state but no TUI is running — "
              "entries ignored (fossil state)")
    return 0


# --------------------------------------------------------------------------
# delete
# --------------------------------------------------------------------------


def resolve(tokens: list[str], sessions: list[dict]) -> tuple[list[dict], list[str]]:
    by_index = {i + 1: s for i, s in enumerate(sessions)}
    by_id = {s["id"]: s for s in sessions}
    picked, problems = [], []
    seen: set[str] = set()
    for tok in tokens:
        s = None
        if tok.startswith("ses_"):
            s = by_id.get(tok)
            if s is None:
                problems.append(f"{tok}: no such session")
        elif tok.isdigit():
            s = by_index.get(int(tok))
            if s is None:
                problems.append(f"#{tok}: no such index")
        else:
            problems.append(f"{tok}: not an index or session id")
        if s is not None and s["id"] not in seen:
            seen.add(s["id"])
            picked.append(s)
    return picked, problems


def cmd_delete(args: argparse.Namespace) -> int:
    sessions, _, _, _ = build_rows()
    picked, problems = resolve(args.ids, sessions)
    for p in problems:
        print(f"skip {p}")

    picked_ids = {s["id"] for s in picked}

    def has_picked_ancestor(s: dict) -> bool:
        cur = s["parent_id"]
        while cur:
            if cur in picked_ids:
                return True
            cur = next((x["parent_id"] for x in sessions if x["id"] == cur), None)
        return False

    # a parent takes its children with it, so only roots need deleting
    roots = [s for s in picked if not has_picked_ancestor(s)]

    def is_blocked(s: dict) -> bool:
        return s["open"] or any(c["open"] for c in descendants(sessions, s["id"]))

    blocked = [r for r in roots if is_blocked(r)]
    blocked_ids = {s["id"] for s in blocked}
    todo = [r for r in roots if r["id"] not in blocked_ids]

    label = "Would refuse" if args.dry_run else "Refusing"
    if blocked:
        print(f"{label} open sessions (close them first):")
        for s in blocked:
            print(f"  {MARKER} {s['id']}  {s['title'] or '(untitled)'}")

    if args.dry_run:
        if todo:
            print("Would delete:")
            for s in todo:
                kids = len(descendants(sessions, s["id"]))
                print(f"  {s['id']}  {s['title'] or '(untitled)'}  ({s['msgs']} msgs, {kids} children)")
        else:
            print("Would delete nothing.")
        return 0

    # re-check right before deleting: something may have started since
    active = active_sessions()
    removed, failed = [], []
    gone: list[str] = []  # every id expected to leave the database
    for s in todo:
        if s["id"] in active:
            print(f"  skipped {s['id']} ({s['title'] or '(untitled)'}): became running")
            continue
        kids = descendants(sessions, s["id"])
        r = subprocess.run(
            ["opencode", "api", "delete", f"/api/session/{s['id']}"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if r.returncode == 0:
            removed.append(s)
            gone.append(s["id"])
            gone.extend(c["id"] for c in kids)
            extra = ""
            if kids:
                extra = f" +{len(kids)} child" + ("ren" if len(kids) > 1 else "")
            print(f"  deleted {s['id']}  {s['title'] or '(untitled)'}  ({s['msgs']} msgs{extra})")
        else:
            failed.append((s, (r.stderr or r.stdout).strip()))

    # verify roots and their children really left session_v2
    still = 0
    if gone:
        con = db()
        still = con.execute(
            "select count(*) from session_v2 where id in ({})".format(",".join("?" * len(gone))),
            gone,
        ).fetchone()[0]
        con.close()

    print()
    print(f"{len(removed)} deleted, {len(failed)} failed, {still} still in db.")
    for s, err in failed:
        print(f"  FAILED {s['id']}: {err}")
    return 1 if failed else 0


# --------------------------------------------------------------------------
# sweep
# --------------------------------------------------------------------------


def shell_orphans(con: sqlite3.Connection, min_age: int) -> list[Path]:
    """Files no session_part references, ignoring anything written recently
    (a live session may not have committed its part yet)."""
    cutoff = time.time() - min_age
    orphans = []
    for d in sorted(SHELL.iterdir()) if SHELL.is_dir() else []:
        for f in sorted(d.iterdir()):
            if not f.is_file() or f.stat().st_mtime > cutoff:
                continue
            n = con.execute(
                "select count(*) from session_part where data like ?",
                (f"%{f.name}%",),
            ).fetchone()[0]
            if n == 0:
                orphans.append(f)
    return orphans


def snapshot_orphans(con: sqlite3.Connection) -> list[Path]:
    if not SNAPSHOT.is_dir():
        return []
    out = []
    for d in sorted(SNAPSHOT.iterdir()):
        if not d.is_dir():
            continue
        n = con.execute(
            "select count(*) from session_v2 where project_id = ?", (d.name,)
        ).fetchone()[0]
        if n == 0:
            out.append(d)
    return out


def prune_tabs(dry_run: bool) -> tuple[list[str], str]:
    """Drop tab entries that point at sessions which no longer exist.

    Refused while a TUI is alive: the TUI owns tabs.json and would
    overwrite any edit at its next flush. Returns (dead ids, status)
    with status one of ok / skipped / missing."""
    if tui_running():
        return [], "skipped"
    try:
        data = json.loads(TABS.read_text())
    except (OSError, ValueError):
        return [], "missing"
    live = {s["id"] for s in load_sessions()}
    dead: list[str] = []

    def prune(info: dict) -> None:
        tabs = info.get("tabs") or []
        for tab in tabs:
            sid = tab.get("sessionID")
            if sid and sid not in live:
                dead.append(sid)
        info["tabs"] = [t for t in tabs if t.get("sessionID") in live]
        unread = info.get("unread")
        if isinstance(unread, dict):
            for key in [k for k in unread if k.startswith("ses_") and k not in live]:
                dead.append(key)
                del unread[key]

    g = data.get("global")
    if isinstance(g, dict):
        prune(g)
    for info in (data.get("cwd") or {}).values():
        if isinstance(info, dict):
            prune(info)
    dead = sorted(set(dead))
    if dead and not dry_run:
        tmp = TABS.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")))
        tmp.replace(TABS)
    return dead, "ok"


def cmd_sweep(args: argparse.Namespace) -> int:
    con = db()
    shell_files = shell_orphans(con, args.min_age)
    snap_dirs = snapshot_orphans(con)
    con.close()

    shell_bytes = sum(f.stat().st_size for f in shell_files if f.exists())
    snap_sizes = {
        d: sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        for d in snap_dirs
    }
    snap_bytes = sum(snap_sizes.values())

    print("Leftovers")
    print(f"  shell outputs (unreferenced): {len(shell_files)} files, {human(shell_bytes)}")
    for f in shell_files[:10]:
        print(f"    {f.relative_to(DATA)}  {human(f.stat().st_size)}")
    if len(shell_files) > 10:
        print(f"    … {len(shell_files) - 10} more")
    print(f"  snapshot repos (project has no sessions): {len(snap_dirs)}")
    for d in snap_dirs:
        print(f"    {d.relative_to(DATA)}  {human(snap_sizes[d])}")

    if args.tabs:
        dead, status = prune_tabs(args.dry_run)
        if status == "skipped":
            print("  tabs.json: skipped — a TUI is running and owns the file")
        elif status == "missing":
            print("  tabs.json: not found")
        elif dead:
            verb = "would prune" if args.dry_run else "pruned"
            print(f"  tabs.json: {verb} {len(dead)} stale tab entry(ies): " + ", ".join(dead))
        else:
            print("  tabs.json: no stale tab entries")
    if PROMPTS.exists():
        print(f"  prompt history: {human(PROMPTS.stat().st_size)} ({args.prompts and 'will be cleared' or 'kept'})")
    if LOG.exists():
        print(f"  service log:    {human(LOG.stat().st_size)}")

    if args.dry_run:
        print("\nDry run — nothing removed.")
        return 0

    removed, failed = 0, 0
    for f in shell_files:
        try:
            f.unlink(missing_ok=True)
            removed += 1
        except OSError as e:
            failed += 1
            print(f"  FAILED {f.name}: {e}")
    for d in snap_dirs:
        r = subprocess.run(["rm", "-rf", "--", str(d)], capture_output=True, text=True)
        if r.returncode == 0:
            removed += 1
        else:
            failed += 1
            print(f"  FAILED snapshot {d.name}: {r.stderr.strip()}")
    if args.prompts and PROMPTS.exists():
        PROMPTS.write_text("")

    note = f", {failed} failed" if failed else ""
    print(f"\nRemoved {removed} item(s){note}, freed about {human(shell_bytes + snap_bytes)}.")
    if PROMPTS.exists() and args.prompts:
        print("Prompt history cleared.")
    return 0


# --------------------------------------------------------------------------


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("list", help="list sessions with open markers")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(func=cmd_list)

    pd = sub.add_parser("delete", help="delete sessions by index or id")
    pd.add_argument("ids", nargs="+")
    pd.add_argument("--dry-run", action="store_true")
    pd.set_defaults(func=cmd_delete)

    ps = sub.add_parser("sweep", help="remove leftover files")
    ps.add_argument("--dry-run", action="store_true")
    ps.add_argument("--prompts", action="store_true", help="clear prompt history")
    ps.add_argument("--tabs", action="store_true", help="prune tabs.json entries for deleted sessions")
    ps.add_argument(
        "--min-age",
        type=int,
        default=120,
        help="ignore shell files newer than this many seconds (default 120)",
    )
    ps.set_defaults(func=cmd_sweep)

    args = p.parse_args()
    if not DB.exists():
        print(f"no database at {DB}", file=sys.stderr)
        return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
