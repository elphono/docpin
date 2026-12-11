"""`annotate`: register documents, run the daemon, talk to it.

    annotate register <path> [--session ID] [--cwd DIR] [--hook]
    annotate wait <id>
    annotate list
    annotate is-document <path>
    annotate open [<id>]
    annotate send <id>
    annotate new-session <id>
    annotate resend <id>
    annotate forget <id> [--delete]
    annotate sessions
    annotate attach <id> <session> [--cwd DIR]
    annotate detach <id>
    annotate folders [add | remove | exclude | unexclude <folder>]
    annotate rescan [--days N] [--folder <folder>]
    annotate cleanup [--session ID | --list | --run]
    annotate serve
    annotate service
    annotate tray [--uninstall] [--start] [--once]
    annotate status
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import (__version__, browser, claude, cleanup, client, config, folders, prompt,
               registry, scanner, server, service, tray)

log = logging.getLogger("annotate")


def _url(cfg: config.Config, doc_id: str) -> str:
    # 127.0.0.1, not localhost: see server.AnnotateServer.base_url.
    return f"http://127.0.0.1:{cfg.port}/docs/{doc_id}"


def cmd_register(args: argparse.Namespace, cfg: config.Config) -> int:
    if args.hook and not folders.wanted(Path(args.path)):
        # The hook hands over every .html a session writes: the rule of what
        # is a document lives here, in folders.wanted, and nowhere else.
        return 0
    entry = registry.register(Path(args.path), session=args.session,
                              cwd=Path(args.cwd) if args.cwd else None)
    if args.hook:
        print(json.dumps(hook_output(cfg, entry)))
        return 0
    print(f"{entry['id']}  {entry['status']}  {entry['title']}")
    print(_url(cfg, entry["id"]))
    return 0


def _listening(cfg: config.Config, doc_id: str, session: str = "") -> bool:
    """Whether a session waits for the notes of `doc_id`. With `session`, only
    one that may take them: the session that wrote the document last."""
    path = f"/api/docs/{doc_id}"
    if session:
        path += f"?session={quote(session, safe='')}"
    try:
        data = client.call(cfg.port, "GET", path, timeout=3)
    except client.ClientError:
        return False
    return bool(data.get("listening"))


# Set by hooks/register-on-write.py when a subagent wrote the document (the
# hook input's `agent_id`). A variable and not a flag: an older `annotate` that
# the launcher may still run ignores it, where argparse would refuse a flag.
SUBAGENT_VARIABLE = "ANNOTATE_SUBAGENT"


def hook_output(cfg: config.Config, entry: dict[str, object]) -> dict[str, object]:
    """What the PostToolUse hook prints: tell the writing session how to get
    the user's notes back, unless a session already listens for them.

    Telling it on every write would repeat the same paragraph each time the
    session edits its document, answering notes included.

    A subagent is told NOT to start `annotate wait`: a background command
    ends with the subagent that started it, the notes would come back to no
    one, and while it lives the document counts as listened to, which
    silences this answer for the session that talks to the user. It reports
    the address and the command instead, for that session to start."""
    doc_id = str(entry["id"])
    # Silenced only by a session that may take the notes: the one that wrote it last.
    if _listening(cfg, doc_id, str(entry.get("session_id") or "")):
        return {}
    if os.environ.get(SUBAGENT_VARIABLE):
        context = (
            f"annotate: {entry['path']} is registered as document {doc_id}; the user "
            f"reads and annotates it at {_url(cfg, doc_id)} . You are a subagent: do "
            f"NOT start `annotate wait` yourself. It would end with you, and the "
            f"user's notes would be lost. Instead, copy into your final report, word "
            f"for word, the address {_url(cfg, doc_id)} and the command "
            f"`{prompt.wait_command(doc_id)}`, so that the session that launched you "
            f"starts that command once, in the background, and gives the user the "
            f"link.")
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                       "additionalContext": context}}
    context = (
        f"annotate: {entry['path']} is registered as document {doc_id}; the user "
        f"reads and annotates it at {_url(cfg, doc_id)} . So that the user's notes "
        f"come back to THIS conversation, start this command once, as a background "
        f"command (run_in_background), and do not wait for it: "
        f"`{prompt.wait_command(doc_id)}`. It ends when the user sends notes, and "
        f"its output is the notes. Skip it if it is already running for {doc_id}.")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "additionalContext": context}}


def cmd_wait(args: argparse.Namespace, cfg: config.Config) -> int:
    """Wait for the user's notes on a document; print them and exit.

    Meant to run as a BACKGROUND command of a Claude Code session: when it
    exits, Claude Code hands its output to that session. It never exits on
    its own otherwise: a daemon restart or an unreachable daemon only makes
    it ask again a few seconds later, since waking the session up to say
    "nothing happened" would be noise in the conversation.
    """
    registry.get(args.id)  # an unknown id is an error now, not a silent wait
    body = {"session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""),
            "cwd": os.getcwd()}
    while True:
        try:
            result = client.call(cfg.port, "POST", f"/api/docs/{args.id}/wait", body,
                                 timeout=server.WAIT_HOLD + 20)
        except client.DaemonUnreachable:
            time.sleep(args.retry)
            continue
        text = result.get("prompt")
        if isinstance(text, str) and text:
            print(text)
            return 0


def cmd_is_document(args: argparse.Namespace, cfg: config.Config) -> int:
    """Exit 0 if `path` is in a folder docpin tracks, as an HTML document would
    be, else 1: the eli check asks this (one rule, in folders.py),
    for a Markdown file too, since it is the HTML the user should have got."""
    path = Path(args.path)
    found = folders.wanted(path.with_suffix(".html"))
    print("document" if found else "not a document")
    return 0 if found else 1


def cmd_list(args: argparse.Namespace, cfg: config.Config) -> int:
    docs = registry.summary()
    if not docs:
        print("no document registered")
        return 0
    for doc in docs:
        missing = "" if doc["exists"] else "  (file missing)"
        print(f"{doc['id']}  {doc['status']:<9}  {doc['pending']}/{doc['annotations']} "
              f"to send  {doc['path']}{missing}")
    return 0


def cmd_open(args: argparse.Namespace, cfg: config.Config) -> int:
    """Open a document, or without one the home page: the way to the page
    where the tray icon does not exist (Linux, macOS)."""
    if args.id:
        registry.get(args.id)
    url = _url(cfg, args.id) if args.id else f"http://127.0.0.1:{cfg.port}/"
    opener = browser.open_url(url)
    print(f"opened {url} with {opener}")
    return 0


def _post(cfg: config.Config, doc_id: str, action: str) -> int:
    result = client.call(cfg.port, "POST", f"/api/docs/{doc_id}/{action}", timeout=60)
    print(result.get("message") or result)
    return 0


def cmd_send(args: argparse.Namespace, cfg: config.Config) -> int:
    return _post(cfg, args.id, "send")


def cmd_new_session(args: argparse.Namespace, cfg: config.Config) -> int:
    return _post(cfg, args.id, "new-session")


def cmd_resend(args: argparse.Namespace, cfg: config.Config) -> int:
    return _post(cfg, args.id, "resend")


def cmd_sync(args: argparse.Namespace, cfg: config.Config) -> int:
    """The sync between machines, through the daemon. `send` without an id
    sends the session it is typed in (`! annotate sync send`)."""
    if args.action == "send":
        session = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
        if not session:
            raise client.ClientError("which session? Give its id, or type `! annotate sync "
                                     "send` inside the session itself")
        result = client.call(cfg.port, "POST", "/api/sync/send", {"session": session},
                             timeout=300)
        print(result.get("message") or result)
        return 0
    if args.action == "poll":
        result = client.call(cfg.port, "POST", "/api/sync/poll", timeout=300)
        if result.get("error"):
            raise client.ClientError(str(result["error"]))
        print(f"{len(result.get('received') or [])} session(s) received")
        return 0
    data = client.call(cfg.port, "GET", "/api/sync", timeout=10)
    settings, poll = data["settings"], data.get("last_poll") or {}
    print(f"sync {'on' if settings['enabled'] else 'off'}, as {settings['machine_name']}, "
          f"store {settings['store']}; last check {poll.get('at') or 'never'}"
          + (f" (error: {poll['error']})" if poll.get("error") else ""))
    for folder in settings["allowed"]:
        print(f"  may leave: {folder}")
    for item in data.get("arrivals") or []:
        print(f"  arrived: {item['session_id'][:8]}  {item['status']:<12} "
              f"{item.get('title') or ''}  {item.get('cwd') or item.get('error') or ''}")
    return 0


def cmd_forget(args: argparse.Namespace, cfg: config.Config) -> int:
    try:
        client.call(cfg.port, "DELETE",
                    f"/api/docs/{args.id}" + ("?delete=1" if args.delete else ""))
    except client.DaemonUnreachable:
        # Without a daemon nobody can be running a session: forget directly.
        registry.forget(args.id, delete_file=args.delete)
    print(f"forgot {args.id}" + (" and deleted its file" if args.delete else ""))
    return 0


def cmd_sessions(args: argparse.Namespace, cfg: config.Config) -> int:
    """The conversations a document can be attached to, as the index page
    offers them: open ones first, then the most recently active."""
    items = claude.sessions()
    if not items:
        print("no conversation of this machine can be resumed")
        return 0
    for item in items:
        when = datetime.fromtimestamp(item["last_active"]).strftime("%Y-%m-%d %H:%M")
        print(f"{item['id']}  {'open' if item['open'] else '    '}  {when}  "
              f"{item['title'] or '(untitled)'}  {item['cwd']}")
    return 0


def cmd_attach(args: argparse.Namespace, cfg: config.Config) -> int:
    """Straight to the registry, daemon or not: like `register --session`,
    an attach only rewrites the entry, under the registry lock."""
    entry = registry.attach(args.id, args.session, args.cwd)
    if entry["session_id"]:
        label = claude.title(entry["session_id"]) or "untitled"
        print(f"{args.id} attached to {entry['session_id']} ({label}), folder {entry['cwd']}")
    else:
        print(f"{args.id} detached: no known session")
    return 0


def cmd_detach(args: argparse.Namespace, cfg: config.Config) -> int:
    args.session, args.cwd = "", None
    return cmd_attach(args, cfg)


def _listeners(cfg: config.Config) -> Callable[[str], bool]:
    """Which documents a session waits for, as the daemon knows it: a batch
    of the command line (rescan, excluded folder, cleanup) never takes one.
    Read only: the batch itself runs here, on this registry. With no daemon,
    nobody can be waiting (a wait is a request the daemon holds); any other
    error stops the command before it unmanages anything."""
    try:
        data = client.call(cfg.port, "GET", "/api/docs", timeout=5)
    except client.DaemonUnreachable:
        return lambda doc_id: False
    ids = {str(d.get("id")) for d in data.get("docs", []) if d.get("listening")}
    return ids.__contains__


def _print_kept(kept: list[dict[str, Any]]) -> None:
    for item in kept:
        print(f"  kept {item['id']}  ({item['reason']})  {item['path']}")


def cmd_folders(args: argparse.Namespace, cfg: config.Config) -> int:
    if args.action == "add":
        entry = folders.add(args.folder)
        print(f"tracked: {entry['path']} (every .html under it); "
              f"`annotate rescan --folder {entry['path']}` takes its recent files")
        return 0
    if args.action == "remove":
        print(f"no longer tracked: {folders.remove(args.folder)['path']}")
        return 0
    if args.action == "exclude":
        result = folders.exclude(args.folder, listening=_listeners(cfg))
        print(server.excluded_message(result["folder"]["path"], len(result["forgotten"]),
                                      len(result["kept"])))
        _print_kept(result["kept"])
        return 0
    if args.action == "unexclude":
        print(f"no longer excluded: {folders.unexclude(args.folder)['path']}")
        return 0
    for item in folders.load():
        rule = "only under a docs/ folder" if item["docs_only"] else "every .html"
        if item.get("scan") is False:
            rule += ", when a session writes it (never walked)"
        missing = "" if Path(item["path"]).is_dir() else "  (missing)"
        print(f"{item['path']}  {rule}{missing}")
    for folder in folders.load_excluded():
        missing = "" if folder.is_dir() else "  (missing)"
        print(f"{folder}  excluded: nothing under it is a document{missing}")
    return 0


def cmd_rescan(args: argparse.Namespace, cfg: config.Config) -> int:
    days = scanner.check_days(args.days)
    only = str(folders.normalise(args.folder)) if args.folder else None
    result = scanner.rescan(days, only, listening=_listeners(cfg))
    print(f"{len(result['added'])} document(s) registered from the last {days:g} day(s), "
          f"{len(result['removed'])} older one(s) unmanaged")
    _print_kept(result["kept"])
    return 0


def cmd_cleanup(args: argparse.Namespace, cfg: config.Config) -> int:
    """"Cleanup files" from the command line (cleanup.py): the batch, as the
    page's button does; `--list` the files waiting for deletion; `--run` the
    deletions due now, without waiting for the daemon's hourly look."""
    if args.session and (args.list or args.run_now):
        raise cleanup.CleanupError("--session goes with the batch, not with --list or --run")
    if args.list:
        items = cleanup.listing()
        if not items:
            print("no file waits for deletion")
        for item in items:
            print(f"deleted on {cleanup.day_of(item['due_at'])}  "
                  f"(cleaned {cleanup.day_of(item['cleaned_at'])})  {item['path']}")
        return 0
    if args.run_now:
        swept = cleanup.sweep()
        for path in swept["deleted"]:
            print(f"deleted {path}")
        print(f"{len(swept['deleted'])} file(s) deleted, {len(swept['released'])} kept "
              f"(touched or listed again since their cleanup, or gone)")
        return 0
    result = cleanup.batch(_listeners(cfg), session=args.session or "")
    print(cleanup.message(len(result["forgotten"]), len(result["kept"]),
                          session=args.session or "", missing=cleanup.missing(result)))
    _print_kept(result["kept"])
    return 0


def cmd_serve(args: argparse.Namespace, cfg: config.Config) -> int:
    return server.serve(cfg)


def cmd_service(args: argparse.Namespace, cfg: config.Config) -> int:
    target = service.write_unit()
    print(f"unit written: {target}\n")
    print("to enable it:")
    print("  loginctl enable-linger $USER     # otherwise it dies with the last session")
    print("  systemctl --user daemon-reload")
    print(f"  systemctl --user enable --now {service.UNIT_NAME}")
    print("to follow it:")
    print(f"  journalctl --user -u {service.UNIT_NAME} -f")
    return 0


def cmd_tray(args: argparse.Namespace, cfg: config.Config) -> int:
    if args.once:
        code, text = tray.once(cfg.port)
        print(text)
        return code
    print(tray.run_powershell(tray.shortcut_script(cfg.port, uninstall=args.uninstall)))
    if args.uninstall:
        return 0
    if args.start:
        print(f"icon started (launcher pid {tray.launch(cfg.port)})")
    else:
        print("the icon starts at the next Windows logon; to start it now:")
        print("  annotate tray --start")
    print("to check it without a screen:")
    print("  annotate tray --once")
    return 0


def cmd_status(args: argparse.Namespace, cfg: config.Config) -> int:
    try:
        data = client.call(cfg.port, "GET", "/api/docs", timeout=3)
    except client.DaemonUnreachable:
        print(f"daemon unreachable on 127.0.0.1:{cfg.port} "
              f"(systemctl --user status {service.UNIT_NAME})")
        return 1
    docs = data.get("docs", [])
    counts = Counter(d.get("status") for d in docs)
    listening = sum(1 for d in docs if d.get("listening"))
    parts = [f"{counts[s]} {s}" for s in registry.STATUSES if counts[s]]
    # Which docpin the daemon runs, and whether a restart would run another:
    # nothing said it when an older launcher took `current` back (runtime.py).
    version = data.get("version")
    print(f"daemon up on :{cfg.port}" + (f", docpin {version}" if version else "")
          + f", {len(docs)} document(s)"
          + (": " + ", ".join(parts) if parts else "")
          + (f"; {listening} with a session listening" if listening else "")
          + ("; stale: its code changed on disk since it started, restart it"
             if data.get("stale") else ""))
    return 0


def cmd_refresh(args: argparse.Namespace, cfg: config.Config) -> int:
    """At the start of a session (the plugin's SessionStart hook). The launcher
    has just installed this version's code (runtime.install); a daemon still
    running the code of before is restarted. Under systemd, through the page's
    own route; refused there, the daemon docpin started itself without systemd
    (the only kind on macOS) is stopped and started again on the new copy. A
    daemon started by hand is left alone. A plugin update then needs nothing
    more than a new session: until 2026-11-04 the new code waited for the first
    docpin command, and "Restart daemon" relaunched the old one; until
    2026-11-06, a daemon started without systemd kept the old code until the
    machine restarted.

    Silent, because what a SessionStart hook prints goes into the session's
    context; never an error, because the session's start must not depend on the
    daemon; and never a start of a daemon that was not running. A session
    waiting for notes reconnects (`annotate wait` retries every 5 s)."""
    try:
        if not client.call(cfg.port, "GET", "/api/docs", timeout=2).get("stale"):
            return 0
        try:
            client.call(cfg.port, "POST", "/api/daemon/restart", timeout=2)
            return 0
        except client.DaemonUnreachable:
            raise
        except client.ClientError as refused:          # not systemd's daemon
            pid = service.on_demand_daemon(cfg.port)
            if pid is None:
                log.debug("refresh: %s; no daemon of docpin's own start listens", refused)
                return 0
        service.stop_daemon_process(pid, cfg.port)
        client.ensure_daemon(cfg.port, service.start_daemon)
    except (client.ClientError, service.ServiceError, OSError) as exc:
        log.debug("refresh: %s", exc)
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="annotate", description=__doc__.splitlines()[0])
    top.add_argument("-v", "--verbose", action="store_true")
    # Which code runs: the plugin's stable copy (runtime.py), or a clone.
    top.add_argument("--version", action="version", version=(
        f"docpin {__version__} ({Path(__file__).resolve().parent})"))
    sub = top.add_subparsers(dest="command", required=True)

    p = sub.add_parser("register", help="register an HTML document")
    p.add_argument("path")
    p.add_argument("--session", default=None,
                   help="id of the producing Claude Code session ('' clears it)")
    p.add_argument("--cwd", default=None, help="working directory of that session")
    p.add_argument("--hook", action="store_true",
                   help="print the JSON the Claude Code hook forwards (internal)")
    p.set_defaults(run=cmd_register)

    p = sub.add_parser("wait", help="wait for the user's notes on a document, print "
                                    "them (run it in the background of a session)")
    p.add_argument("id")
    p.add_argument("--retry", type=float, default=5.0, help=argparse.SUPPRESS)
    p.set_defaults(run=cmd_wait)

    sub.add_parser("list", help="one line per document").set_defaults(run=cmd_list)

    p = sub.add_parser("is-document", help="exit 0 if this path is in a tracked folder")
    p.add_argument("path")
    p.set_defaults(run=cmd_is_document)

    p = sub.add_parser("open", help="open a document in the browser, or the home page")
    p.add_argument("id", nargs="?", default=None)
    p.set_defaults(run=cmd_open)

    for name, run, text in (("send", cmd_send, "hand the unsent notes to a session"),
                            ("new-session", cmd_new_session,
                             "open the unsent notes in a NEW session (terminal tab)"),
                            ("resend", cmd_resend,
                             "send the last batch again (it never reached the session)")):
        p = sub.add_parser(name, help=text)
        p.add_argument("id")
        p.set_defaults(run=run)

    p = sub.add_parser("forget", help="stop tracking a document")
    p.add_argument("id")
    p.add_argument("--delete", action="store_true", help="also delete the file")
    p.set_defaults(run=cmd_forget)

    sub.add_parser("sessions", help="the conversations a document can be attached to"
                   ).set_defaults(run=cmd_sessions)

    p = sub.add_parser("attach", help="attach a document to a conversation of this machine")
    p.add_argument("id")
    p.add_argument("session", help="its session id (`annotate sessions`); '' detaches")
    p.add_argument("--cwd", default=None,
                   help="folder to resume it in (default: the one it started in)")
    p.set_defaults(run=cmd_attach)

    p = sub.add_parser("detach", help="the document no longer has a known session")
    p.add_argument("id")
    p.set_defaults(run=cmd_detach)

    p = sub.add_parser("folders", help="the folders whose HTML files are tracked, "
                                       "and those excluded")
    p.add_argument("action", nargs="?", choices=("add", "remove", "exclude", "unexclude"))
    p.add_argument("folder", nargs="?")
    p.set_defaults(run=cmd_folders)

    p = sub.add_parser("rescan", help="register the documents written in the last days, "
                                      "unmanage the older ones")
    p.add_argument("--days", default=None,
                   help=f"how far back, in days (default {scanner.DEFAULT_DAYS})")
    p.add_argument("--folder", default=None,
                   help="only this tracked folder (and only what is under it is unmanaged)")
    p.set_defaults(run=cmd_rescan)

    p = sub.add_parser("cleanup", help="unmanage the documents without a known session "
                                       "(or of one session); their files are deleted later "
                                       "if untouched")
    what = p.add_mutually_exclusive_group()
    p.add_argument("--session", default=None,
                   help="the documents of this session (default: those without a known one)")
    what.add_argument("--list", action="store_true",
                      help="the files waiting for deletion, and when")
    # `run` is the attribute every command sets for main(): not this flag's.
    what.add_argument("--run", action="store_true", dest="run_now",
                      help="apply the deletions due now")
    p.set_defaults(run=cmd_cleanup)

    p = sub.add_parser("sync", help="carry a conversation to your other machine")
    p.add_argument("action", nargs="?", default="status", choices=("send", "poll", "status"))
    p.add_argument("session", nargs="?", help="for send: its id (default: this session)")
    p.set_defaults(run=cmd_sync)

    sub.add_parser("serve", help="run the daemon").set_defaults(run=cmd_serve)
    sub.add_parser("service", help="write the systemd user unit").set_defaults(
        run=cmd_service)

    p = sub.add_parser("tray", help="install the Windows tray icon at logon")
    p.add_argument("--uninstall", action="store_true", help="remove the shortcut")
    p.add_argument("--start", action="store_true", help="also start the icon now")
    p.add_argument("--once", action="store_true",
                   help="print what the icon would show, then exit")
    p.set_defaults(run=cmd_tray)

    sub.add_parser("status", help="what the daemon does, in one line").set_defaults(
        run=cmd_status)
    sub.add_parser("refresh", help="restart a daemon that runs older code than this one "
                   "(the plugin runs it at each session start)").set_defaults(run=cmd_refresh)
    return top


# The commands that need a daemon, started on demand when the plugin's
# `bin/annotate` launched them (decision Q5). `status` reports, it never starts.
AUTOSTART = frozenset({"register", "wait", "open", "send", "new-session", "resend", "sync"})


def _autostart(args: argparse.Namespace, cfg: config.Config) -> None:
    if args.command == "register" and not (args.hook and folders.wanted(Path(args.path))):
        return
    try:
        how = client.ensure_daemon(cfg.port, service.start_daemon)
    except client.DaemonUnreachable as exc:
        log.warning("the daemon did not start: %s (see %s)", exc,
                    config.data_dir() / "daemon.log")
        return
    if how != "running":
        log.info("daemon %s on 127.0.0.1:%s", how, cfg.port)


ERRORS = (config.ConfigError, registry.RegistryError, client.ClientError,
          browser.OpenError, server.ServerError, service.ServiceError,
          tray.TrayError, scanner.ScanError, folders.FoldersError, cleanup.CleanupError,
          subprocess.SubprocessError)


def main(argv: list[str] | None = None) -> int:
    top = parser()
    args = top.parse_args(argv)
    if args.command == "folders" and bool(args.action) != bool(args.folder):
        top.error("folders add|remove|exclude|unexclude needs a folder")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s", stream=sys.stderr)
    try:
        cfg = config.load_config()
        if os.environ.get("ANNOTATE_AUTOSTART") == "1" and args.command in AUTOSTART:
            _autostart(args, cfg)
        return int(args.run(args, cfg))
    except ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
