"""ace sync | watch | drive | courses | due | missing | ics | search | serve | mcp | mcp-config"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path


def local(iso: str | None) -> str:
    if not iso:
        return "no date"
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%a %b %d  %I:%M %p")


def print_items(items: list[dict]) -> None:
    if not items:
        print("Nothing here.")
        return
    for it in items:
        status = f"[{it['status']}]" if it.get("status") else ""
        pts = f"  {it['points']:g} pts" if it.get("points") else ""
        print(f"{local(it['start_at']):<24} {it.get('course') or '':<12} {status:<12} {it['title']}{pts}")


def run_sync(cfg, store, courses=None) -> None:
    from .canvas_client import CanvasClient
    from .sync import sync_all

    client = CanvasClient(cfg.base_url, cfg.token)
    try:
        stats = sync_all(client, store, cfg.courses_dir, courses)
    finally:
        client.close()
    print("\nUpdated:", ", ".join(f"{v} {k}s" for k, v in stats.synced.items()) or "nothing new")
    if stats.failed:
        print("No access to:", ", ".join(f"{v} {k}s" for k, v in stats.failed.items()),
              "(usually locked or unpublished by the prof)")
    print(f"Saved in {cfg.courses_dir}")


def run_push(cfg, store, files_only=False, recheck=False) -> None:
    from .drive import DriveClient
    from .drive_push import Pusher
    from .google_auth import token_getter

    drive = DriveClient(token_getter(cfg))
    try:
        stats = Pusher(store, drive, cfg.courses_dir, cfg.drive_folder).push(files_only, recheck)
    finally:
        drive.close()
    print(f"Google Drive ({cfg.drive_folder}/): {stats.summary()}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="ace")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="download/refresh course content from Canvas")
    s.add_argument("--course", type=int, action="append", help="only sync this course id (repeatable)")
    s.add_argument("--drive", action="store_true", help="also push new/changed files to Google Drive")
    w = sub.add_parser("watch", help="keep syncing every N minutes and push new stuff to Drive")
    w.add_argument("--every", type=float, default=30, help="minutes between syncs (default 30)")
    w.add_argument("--no-drive", action="store_true", help="only sync, don't upload")
    w.add_argument("--files-only", action="store_true", help="only upload real files, not the .md notes")
    g = sub.add_parser("drive", help="google drive: login / push")
    gsub = g.add_subparsers(dest="drive_cmd", required=True)
    gsub.add_parser("login", help="sign in to google (opens your browser)")
    gp = gsub.add_parser("push", help="upload anything new or changed")
    gp.add_argument("--files-only", action="store_true", help="only upload real files, not the .md notes")
    gp.add_argument("--recheck", action="store_true",
                    help="ask drive about every file again (re-uploads ones you deleted from drive)")
    sub.add_parser("courses", help="list synced courses and what's in each")
    d = sub.add_parser("due", help="upcoming deadlines")
    d.add_argument("--days", type=float, default=14)
    d.add_argument("--course")
    d.add_argument("--all", action="store_true", help="include stuff already submitted")
    m = sub.add_parser("missing", help="past due and not submitted")
    m.add_argument("--course")
    i = sub.add_parser("ics", help="export deadlines + events to an .ics file for your calendar app")
    i.add_argument("--out", default="ace.ics")
    i.add_argument("--days", type=float, default=120)
    i.add_argument("--course")
    q = sub.add_parser("search", help="quick search from the terminal")
    q.add_argument("query")
    q.add_argument("--course")
    v = sub.add_parser("serve", help="run the REST API")
    v.add_argument("--port", type=int, default=8000)
    sub.add_parser("mcp", help="run the MCP server (stdio) for AI assistants")
    sub.add_parser("mcp-config", help="print the Claude Desktop config for this install")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from . import service
    from .config import load_settings
    from .storage import Store

    if args.cmd == "sync":
        cfg = load_settings()
        store = Store(cfg.db_path)
        run_sync(cfg, store, args.course)
        if args.drive:
            run_push(cfg, store)
        return

    if args.cmd == "watch":
        cfg = load_settings()
        store = Store(cfg.db_path)
        if not args.no_drive:
            from .google_auth import token_getter

            token_getter(cfg)  # fail now, not in 30 minutes, if not signed in
        print(f"Checking Canvas every {args.every:g} min, Ctrl+C to stop.")
        try:
            while True:
                print(f"\n--- {datetime.now():%a %b %d %I:%M %p} ---")
                try:
                    run_sync(cfg, store)
                    if not args.no_drive:
                        run_push(cfg, store, args.files_only)
                except Exception as exc:  # noqa: BLE001
                    # wifi dropped, laptop just woke up, canvas down... try again next round
                    print(f"Sync failed ({exc}), trying again next round.")
                time.sleep(args.every * 60)
        except KeyboardInterrupt:
            print("\nStopped.")
        return

    if args.cmd == "drive":
        cfg = load_settings(require_token=False)
        if args.drive_cmd == "login":
            from .google_auth import login

            login(cfg)
            print("Signed in. Now run: ace drive push")
        else:
            run_push(cfg, Store(cfg.db_path), args.files_only, args.recheck)
        return

    if args.cmd == "mcp":
        from .mcp_server import run

        run()
        return

    cfg = load_settings(require_token=False)
    store = Store(cfg.db_path)
    try:
        if args.cmd == "courses":
            for c in store.list_courses():
                counts = ", ".join(f"{n} {k}s" for k, n in sorted(c["counts"].items()))
                print(f"{c['code'] or c['name']:<30} {counts or 'empty'}   (id {c['id']})")
        elif args.cmd == "due":
            print_items(service.deadlines(store, args.days, args.course, args.all))
        elif args.cmd == "missing":
            print_items(service.missing(store, args.course))
        elif args.cmd == "ics":
            from .ics import to_ics

            items = store.calendar_items(start=service.now_iso(-7), end=service.now_iso(args.days),
                                         course_id=store.resolve_course(args.course))
            Path(args.out).write_text(to_ics(items), encoding="utf-8", newline="")
            print(f"Wrote {len(items)} items to {Path(args.out).resolve()}")
            print("Import it in Google Calendar: Settings > Import & export > Import")
        elif args.cmd == "search":
            results = store.search(args.query, store.resolve_course(args.course), limit=30)
            if not results:
                print("No results. Try fewer words, every word has to match.")
            current = None
            for r in sorted(results, key=lambda r: r["course"] or ""):  # group by course
                if r["course"] != current:
                    current = r["course"]
                    print(f"\n== {current} ==")
                print(f"  [{r['kind']}] {r['title']}\n      {r['snippet'].replace(chr(10), ' ')}")
        elif args.cmd == "serve":
            import uvicorn

            from .api import create_app

            uvicorn.run(create_app(store), host="127.0.0.1", port=args.port)
        elif args.cmd == "mcp-config":
            # use this python + "-m ace" so it works no matter where Claude starts it from
            config = {"mcpServers": {"ace": {
                "command": sys.executable,
                "args": ["-m", "ace", "mcp"],
                "env": {"DATA_DIR": str(cfg.data_dir)},
            }}}
            print(json.dumps(config, indent=2))
            if os.name == "nt":
                where = Path(os.environ.get("APPDATA", "")) / "Claude" / "claude_desktop_config.json"
            else:
                where = Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
            print(f"\nPaste that into {where} (merge it if the file already has mcpServers),"
                  " then fully quit and reopen Claude Desktop.")
    except LookupError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
