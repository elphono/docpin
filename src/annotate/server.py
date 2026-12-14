"""The daemon: an HTTP server on 127.0.0.1 that serves documents and the API.

    GET    /                                 the index page (static/index.html):
                                             every tray control, in the browser
    GET    /docs/<id>                        the HTML, overlay injected, read from disk
    GET    /docs/<id>/files/<relative>       a file next to the document (images…)
    GET    /static/<name>                    annotate.js, annotate.css
    GET    /api/docs                         the registry, with annotation counts, grouped
                                             by session (`open`: a live process of it) and
                                             by repository; `stale`: the code on disk
                                             changed since the daemon started;
                                             `version`: the docpin it runs;
                                             `protected`: why a batch leaves a document
    GET    /api/docs/<id>[?session=<id>]   one entry; with a session, `listening`
                                             is that session's (the hook asks so)
    GET    /api/docs/<id>/annotations        the annotations
    PUT    /api/docs/<id>/annotations        replace them (status -> annotated)
    POST   /api/docs/<id>/send               hand unsent notes to a session
    POST   /api/docs/<id>/new-session        same, in a NEW session (terminal tab)
    POST   /api/docs/<id>/resend             the last batch back to send, then send
    POST   /api/docs/<id>/wait               held until notes come (`annotate wait`)
    POST   /api/docs/<id>/message {text}     a text from the page's own script
                                             (`window.docpin.send`) to its session, by
                                             the notes' three ways; no note touched
    GET    /api/docs/<id>/baseline           the reference (the file at the last send)
                                             and the file now, raw: the page compares them
    POST   /api/docs/<id>/baseline           "Mark as read": the file now becomes the reference
    POST   /api/docs/<id>/open               open the document in the browser
    POST   /api/docs/<id>/session {session, cwd}  attach it to a conversation of this
                                             machine ("" detaches; 400 if not resumable)
    DELETE /api/docs/<id>[?delete=1]         forget it (and delete the file)
    POST   /api/daemon/<restart|stop>        ask systemd (see service.control)
    GET    /api/folders                      the tracked and the excluded folders, and the
                                             rescan state
    POST   /api/folders  {path, days}        track a folder, catch up its recent files
    DELETE /api/folders?path=<folder>        stop tracking it (its documents stay)
    POST   /api/folders/excluded {path}      exclude a folder: nothing under it is a
                                             document, the listed ones are unmanaged
    DELETE /api/folders/excluded?path=<folder>  no longer excluded
    GET    /api/folders/suggest?path=<text>  subfolders, for the folder field
    GET    /api/sessions                     the conversations a document can be attached
                                             to: open first, then most recent (claude.sessions)
    POST   /api/sessions/<session>/resume    a terminal tab resumes it, without a prompt, in
                                             the folder of its most recent listed document;
                                             refused if open, unresumable or unlisted
    POST   /api/sessions/<session>/cleanup       "Cleanup session": the files of this closed
                                             session's documents are deleted now, the
                                             documents unlisted, its conversation removed
                                             (cleanup.clean_session); 409 if open, 404 if
                                             there is nothing to clean
    POST   /api/sessions/<session>/rename {title} the title /rename gives a closed session: one
                                             line appended to its transcript (claude.rename);
                                             409 if open, 404 if it has no transcript
    POST   /api/cleanup  {session, ids}      "Cleanup files": unmanage these documents of the
                                             session ("" none; all of the group without ids);
                                             their files are deleted later if untouched
    POST   /api/scan     {days}              rescan: catch up every tracked folder, and
                                             unmanage what is older than the window (scanner)
    GET    /api/sync                         the sync settings (never a secret), what was
                                             received and sent (sync.py)
    POST   /api/sync     {enabled, store…}   change the settings
    POST   /api/sync/allowed {path}          a folder whose sessions may leave this machine
    DELETE /api/sync/allowed?path=<folder>   no longer
    POST   /api/sync/send {session}          seal the conversation, put it in the store
    POST   /api/sync/poll                    look for arrivals now
    POST   /api/sync/google                  the address of Google's consent page
    GET    /?state=…&code=…                  Google's answer (the redirect URI): no
                                             X-Annotate, the state proves it (GoogleLogins)
    POST   /api/sync/arrivals/<session>/resume   a terminal tab resumes it here
    POST   /api/sync/arrivals/<session>/place {path}  put it in that folder
    DELETE /api/sync/arrivals/<session>      forget the arrival

**Local only, and no open CORS.** The socket is bound to 127.0.0.1. Any web
page in the user's browser can still fire a "simple" cross-site POST at
localhost, and `send` starts a session allowed to edit files: so every
mutating request must carry the `X-Annotate` header (a custom header forces a
CORS preflight, which this server never grants), and an `Origin`, when
present, must be this server's. The `Host` header must name localhost too,
which closes DNS rebinding.

**`/docs/<id>/files/` never serves outside the document's folder**: the
relative path is resolved (symlinks included) and must stay under that
folder; anything else is a 403.
"""
from __future__ import annotations

import json
import logging
import mimetypes
import select
import signal
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import (__version__, browser, claude, cleanup, config, folders, gdrive, htmldoc, inbox,
               listeners, registry, runtime, scanner, sender, service, sync, terminal, vault)
from .config import Config

log = logging.getLogger("annotate")

STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 2 * 1024 * 1024
CLIENT_HEADER = "X-Annotate"
# How long a `wait` request is held before answering "nothing yet"; the client
# asks again at once. Short enough for a proxy-free loopback, long enough to
# keep the polling cost negligible.
WAIT_HOLD = 25.0


class ServerError(Exception):
    """The daemon could not start."""


class Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def contained_file(folder: Path, relative: str) -> Path:
    """`folder/relative`, resolved, or Refused if it leaves `folder`."""
    if "\x00" in relative:
        raise Refused(HTTPStatus.BAD_REQUEST, "invalid path")
    root = folder.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise Refused(HTTPStatus.FORBIDDEN, "path outside the document folder")
    if not target.is_file():
        raise Refused(HTTPStatus.NOT_FOUND, "no such file")
    return target


CODE_DIR = Path(__file__).resolve().parent


def code_fingerprint(folder: Path) -> tuple[tuple[str, int, int], ...]:
    """Name, size and date of every module of `folder`: what tells a daemon
    its Python changed on disk since it started. The page and the overlay are
    read from disk at every request, the Python once: after an update, a new
    page met an old daemon and drew wrong groups without a word (2026-10-09)."""
    found = []
    for path in sorted(folder.glob("*.py")):
        try:
            info = path.stat()
        except OSError:
            continue
        found.append((path.name, info.st_size, info.st_mtime_ns))
    return tuple(found)


class AnnotateServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], cfg: Config,
                 send: sender.Sender) -> None:
        super().__init__(address, Handler)
        self.cfg = cfg
        self.sender = send
        self.wait_hold = WAIT_HOLD
        self.catchups = scanner.CatchUps(send.board.listening)
        self.google = sync.GoogleLogins()
        # A daemon running the plugin's stable copy watches the copy that
        # `current` points at: a new version makes a new copy (runtime.py).
        self.code_dir = runtime.watched(CODE_DIR)
        self.code_at_start = code_fingerprint(self.code_dir)

    @property
    def stale(self) -> bool:
        """True once the code on disk is no longer the code this daemon runs."""
        return code_fingerprint(self.code_dir) != self.code_at_start

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def base_url(self) -> str:
        """The URL handed to Windows. IPv4 loopback, never `localhost`:
        with WSL `networkingMode=mirrored`, Windows resolves `localhost` to
        ::1 first, which a socket bound to 127.0.0.1 in WSL never receives
        (measured 2026-10-05: 127.0.0.1 answers in 22 ms, localhost times
        out)."""
        return f"http://127.0.0.1:{self.port}"


class Handler(BaseHTTPRequestHandler):
    server: AnnotateServer
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:
        log.debug("%s %s", self.address_string(), format % args)

    def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: HTTPStatus, data: object) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._json(status, {"error": message})

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _check_host(self) -> None:
        host = (self.headers.get("Host") or "").lower()
        allowed = {f"{name}:{self.server.port}" for name in
                   ("localhost", "127.0.0.1", "[::1]")}
        if host not in allowed:
            raise Refused(HTTPStatus.FORBIDDEN, f"unexpected Host {host!r}")

    def _check_client(self) -> None:
        if self.headers.get(CLIENT_HEADER) is None:
            raise Refused(HTTPStatus.FORBIDDEN,
                          f"missing {CLIENT_HEADER} header (cross-site request?)")
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() not in {
                f"http://localhost:{self.server.port}",
                f"http://127.0.0.1:{self.server.port}"}:
            raise Refused(HTTPStatus.FORBIDDEN, f"foreign Origin {origin!r}")

    def _body(self) -> object:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise Refused(HTTPStatus.BAD_REQUEST, "bad Content-Length") from exc
        if length > MAX_BODY:
            raise Refused(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large")
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw.decode("utf-8") or "null")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise Refused(HTTPStatus.BAD_REQUEST, f"invalid JSON: {exc}") from exc

    def _route(self, method: str) -> None:
        try:
            self._check_host()
            if method in ("PUT", "POST", "DELETE"):
                self._check_client()
            split = urlsplit(self.path)
            parts = [unquote(p) for p in split.path.split("/") if p]
            self._dispatch(method, parts, parse_qs(split.query), split.path)
        except Refused as exc:
            # A refusal may leave the request body unread: on a kept-alive
            # connection it would be parsed as the next request.
            self.close_connection = True
            self._error(exc.status, str(exc))
        except registry.UnknownDocument as exc:
            self._error(HTTPStatus.NOT_FOUND, str(exc))
        except (registry.InvalidAnnotations, registry.InvalidSession) as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except sender.NothingToSend as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except sender.InvalidMessage as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except service.ServiceError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except claude.SessionOpen as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except (claude.NoConversation, cleanup.NothingToClean) as exc:
            self._error(HTTPStatus.NOT_FOUND, str(exc))
        except claude.ClaudeError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except (folders.FoldersError, scanner.ScanError, cleanup.CleanupError) as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except sync.SyncRefused as exc:
            self._error(HTTPStatus.FORBIDDEN, str(exc))
        except sync.SyncError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
        except gdrive.DriveError as exc:
            log.error("%s %s: %s", method, self.path, exc)
            self._error(HTTPStatus.BAD_GATEWAY, str(exc))
        except vault.VaultError as exc:
            log.error("%s %s: %s", method, self.path, exc)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
        except terminal.TerminalError as exc:
            # A tab that could not be opened (resume a session, resume an
            # arrival): its reason, not a connection cut without an answer.
            log.error("%s %s: %s", method, self.path, exc)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"no terminal could be opened: {exc}")
        except (registry.RegistryError, sender.SendError, browser.OpenError,
                htmldoc.HtmlDocError, listeners.ListenerError) as exc:
            log.error("%s %s: %s", method, self.path, exc)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        self._route("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._route("GET")

    def do_PUT(self) -> None:  # noqa: N802
        self._route("PUT")

    def do_POST(self) -> None:  # noqa: N802
        self._route("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._route("DELETE")

    # -- routes -----------------------------------------------------------
    def _dispatch(self, method: str, parts: list[str],
                  query: dict[str, list[str]], raw_path: str) -> None:
        if method == "GET" and not parts and "state" in query:
            return self._google_answer(query)
        if method == "GET" and not parts:
            return self._send(HTTPStatus.OK, (STATIC / "index.html").read_bytes(),
                              "text/html; charset=utf-8")
        if method == "POST" and parts[:2] == ["api", "daemon"] and len(parts) == 3:
            service.control(parts[2])
            log.info("daemon %s requested from the web page", parts[2])
            return self._json(HTTPStatus.ACCEPTED, {"daemon": parts[2]})
        if method == "GET" and parts[0] == "static" and len(parts) == 2:
            target = contained_file(STATIC, parts[1])
            kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return self._send(HTTPStatus.OK, target.read_bytes(),
                              f"{kind}; charset=utf-8")
        if method == "GET" and parts[0] == "docs" and len(parts) >= 2:
            entry = registry.get(parts[1])
            path = Path(entry["path"])
            if len(parts) == 2:
                return self._document(entry, path)
            if parts[2] == "files" and len(parts) >= 4:
                # Rebuild the relative path from the RAW url, so that an
                # encoded slash or `..` reaches the containment check as is.
                prefix = f"/docs/{parts[1]}/files/"
                relative = unquote(raw_path[len(prefix):]) if raw_path.startswith(prefix) \
                    else "/".join(parts[3:])
                target = contained_file(path.parent, relative)
                kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                return self._send(HTTPStatus.OK, target.read_bytes(), kind)
            raise Refused(HTTPStatus.NOT_FOUND, "not found")
        if parts[:2] == ["api", "docs"]:
            return self._api(method, parts[2:], query)
        if parts[:2] == ["api", "folders"]:
            return self._folders(method, parts[2:], query)
        if parts[:2] == ["api", "sessions"] and len(parts) == 4 and parts[3] == "resume":
            if method != "POST":
                raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "POST only")
            return self._resume(parts[2])
        if parts[:2] == ["api", "sessions"] and len(parts) == 4 \
                and parts[3] in ("cleanup", "rename"):
            if method != "POST":
                raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "POST only")
            if parts[3] == "cleanup":
                return self._session_cleanup(parts[2])
            return self._session_rename(parts[2])
        if parts == ["api", "sessions"]:
            if method != "GET":
                raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "GET only")
            return self._json(HTTPStatus.OK, {"sessions": claude.sessions(),
                                              "limit": claude.SESSION_LIMIT})
        if parts[:2] == ["api", "sync"]:
            return self._sync(method, parts[2:], query)
        if parts == ["api", "cleanup"] and method == "POST":
            return self._cleanup()
        if parts == ["api", "scan"] and method == "POST":
            body = self._body()
            days = scanner.check_days(body.get("days") if isinstance(body, dict) else None)
            started = self.server.catchups.start(days, prune=True)
            if started:
                log.info("rescan of every folder (%g days) requested from the web page", days)
            return self._json(HTTPStatus.ACCEPTED, {"started": started, "days": days})
        raise Refused(HTTPStatus.NOT_FOUND, "not found")

    def _folders(self, method: str, rest: list[str], query: dict[str, list[str]]) -> None:
        if rest == ["suggest"] and method == "GET":
            return self._json(HTTPStatus.OK,
                              folders.subfolders(query.get("path", [""])[0]))
        if rest == ["excluded"]:
            return self._excluded(method, query)
        if rest:
            raise Refused(HTTPStatus.NOT_FOUND, "not found")
        if method == "GET":
            items = [{**i, "exists": Path(i["path"]).is_dir()} for i in folders.load()]
            excluded = [{"path": str(p), "exists": p.is_dir()} for p in folders.load_excluded()]
            return self._json(HTTPStatus.OK, {
                "folders": items, "excluded": excluded, "home": str(folders.home()),
                "default_days": scanner.DEFAULT_DAYS,
                "scan": self.server.catchups.state()})
        if method == "POST":
            body = self._body()
            body = body if isinstance(body, dict) else {}
            days = scanner.check_days(body.get("days"))
            entry = folders.add(str(body.get("path") or ""))
            started = self.server.catchups.start(days, only=entry["path"])
            log.info("folder %s tracked from the web page", entry["path"])
            return self._json(HTTPStatus.CREATED, {"folder": entry, "started": started,
                                                   "days": days})
        if method == "DELETE":
            entry = folders.remove(query.get("path", [""])[0])
            log.info("folder %s no longer tracked", entry["path"])
            return self._json(HTTPStatus.OK, {"removed": entry})
        raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "GET, POST or DELETE")

    def _cleanup(self) -> None:
        """"Cleanup files": the documents of one group the page showed
        (`session`, "" for those without a known session; `ids`, all of the
        group without), unmanaged, their files deleted later (cleanup.py)."""
        body = self._body()
        body = body if isinstance(body, dict) else {}
        session = body.get("session", "")
        result = cleanup.batch(self.server.sender.board.listening, body.get("ids"),
                               session=session)
        gone, kept = len(result["forgotten"]), len(result["kept"])
        log.info("cleanup of %d document(s) of %s requested from the web page", gone,
                 f"session {session}" if session else "no known session")
        return self._json(HTTPStatus.OK, {
            "forgotten": gone, "kept": kept, "after_days": cleanup.after_days(),
            "message": cleanup.message(gone, kept, session=str(session),
                                       missing=cleanup.missing(result))})

    def _resume(self, session: str) -> None:
        """A terminal tab resumes `session`, without a prompt: the user types
        the first message. Never a second tab for an open session; the folder
        is chosen as "Send to session" does, from the most recent listed
        document, not from the transcript, whose `cwd` names the other
        machine's folder for a conversation received from it."""
        if not claude.SESSION_ID.match(session):
            raise Refused(HTTPStatus.BAD_REQUEST, f"{session!r} is not a session id")
        docs = [d for d in registry.summary() if d.get("session_id") == session]
        if not docs:
            raise Refused(HTTPStatus.NOT_FOUND, f"no listed document belongs to session {session}")
        if inbox.open_sessions(session):
            raise Refused(HTTPStatus.CONFLICT, f"session {session} is already open in a "
                                               "terminal: switch to that tab")
        if not claude.resumable(session):
            raise Refused(HTTPStatus.CONFLICT, f"no conversation {session} on this machine: "
                                               "claude --resume would not find it")
        entry = docs[0]                      # summary() is newest first
        cwd = str(registry.usable_cwd(entry.get("cwd"), Path(entry["path"])))
        program = self.server.sender.opener(f"resume-{session[:8]}", cwd,
                                            self.server.cfg.claude_bin, session, "")
        log.info("session %s resumed in a %s from the web page, in %s", session, program, cwd)
        name = claude.title(session) or f"Session {session[:8]}"
        self._json(HTTPStatus.OK, {"session": session, "cwd": cwd, "program": program,
                                   "message": f"{name} resumed in a terminal tab, in {cwd}."})

    def _session_cleanup(self, session: str) -> None:
        """Cleanup session (cleanup.clean_session): the files of a closed
        session's documents are deleted now, its conversation removed. An open
        session is refused before anything is touched."""
        result = cleanup.clean_session(session)
        log.info("session %s cleaned up from the web page: %d file(s) deleted",
                 session, len(result["deleted"]))
        self._json(HTTPStatus.OK, {
            "deleted": len(result["deleted"]), "missing": len(result["missing"]),
            "history": len(result["history"]),
            "message": cleanup.session_message(session, result)})

    def _session_rename(self, session: str) -> None:
        """Rename (claude.rename): the title /rename would give a closed session,
        read from the body's `title`."""
        body = self._body()
        body = body if isinstance(body, dict) else {}
        title = claude.rename(session, body.get("title"))
        log.info("session %s renamed from the web page: %s", session, title)
        self._json(HTTPStatus.OK, {"title": title,
                                   "message": f"Session {session[:8]} renamed: {title}"})

    def _excluded(self, method: str, query: dict[str, list[str]]) -> None:
        if method == "POST":
            body = self._body()
            body = body if isinstance(body, dict) else {}
            result = folders.exclude(str(body.get("path") or ""),
                                     listening=self.server.sender.board.listening)
            gone, kept = len(result["forgotten"]), len(result["kept"])
            log.info("folder %s excluded from the web page, %d document(s) unmanaged",
                     result["folder"]["path"], gone)
            return self._json(HTTPStatus.CREATED, {
                "excluded": result["folder"], "forgotten": gone, "kept": kept,
                "message": excluded_message(result["folder"]["path"], gone, kept)})
        if method == "DELETE":
            entry = folders.unexclude(query.get("path", [""])[0])
            log.info("folder %s no longer excluded", entry["path"])
            return self._json(HTTPStatus.OK, {"removed": entry})
        raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "POST or DELETE")

    def _sync(self, method: str, rest: list[str], query: dict[str, list[str]]) -> None:
        body: Any = self._body() if method == "POST" else None
        body = body if isinstance(body, dict) else {}
        if not rest:
            if method == "GET":
                return self._json(HTTPStatus.OK, sync.overview())
            if method == "POST":
                return self._json(HTTPStatus.OK, {"settings": sync.public(sync.update(body))})
        elif rest == ["allowed"]:
            if method == "POST":
                return self._json(HTTPStatus.CREATED, {"allowed": sync.allow(str(body.get("path") or ""))})
            if method == "DELETE":
                return self._json(HTTPStatus.OK,
                                  {"removed": sync.disallow(query.get("path", [""])[0])})
        elif rest == ["send"] and method == "POST":
            return self._json(HTTPStatus.OK, sync.send(str(body.get("session") or "")))
        elif rest == ["poll"] and method == "POST":
            return self._json(HTTPStatus.OK, sync.poll_once())
        elif rest == ["google"] and method == "POST":
            return self._json(HTTPStatus.OK,
                              {"url": self.server.google.start(f"{self.server.base_url()}/")})
        elif len(rest) >= 2 and rest[0] == "arrivals":
            session, action = rest[1], (rest[2] if len(rest) == 3 else "")
            if method == "DELETE" and not action:
                sync.dismiss(session)
                return self._json(HTTPStatus.OK, {"dismissed": session})
            if method == "POST" and action == "resume":
                return self._json(HTTPStatus.OK, sync.resume(
                    session, self.server.cfg, opener=self.server.sender.opener))
            if method == "POST" and action == "place":
                item = sync.place(session, str(body.get("path") or ""))
                return self._json(HTTPStatus.OK, {"arrival": item, "message":
                                                  f"Placed in {item['cwd']}: Resume here."})
        raise Refused(HTTPStatus.NOT_FOUND, "not found")

    def _google_answer(self, query: dict[str, list[str]]) -> None:
        """Google sends the browser back here after the consent page. Its
        outcome goes to the page in the fragment, which never reaches a server."""
        state = query.get("state", [""])[0]
        code = query.get("code", [""])[0]
        refused = query.get("error", [""])[0]
        try:
            if refused:
                raise sync.SyncError(f"Google says {refused}: nothing was connected")
            self.server.google.finish(state, code)
            outcome = "sync-connected"
        except (sync.SyncError, gdrive.DriveError) as exc:
            log.error("Google connection: %s", exc)
            outcome = "sync-error=" + quote(str(exc))
        self._redirect(f"/#{outcome}")

    def _read_document(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError as exc:
            raise Refused(HTTPStatus.GONE, f"{path} no longer exists") from exc
        except OSError as exc:
            raise Refused(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc)) from exc

    def _document(self, entry: dict[str, Any], path: Path) -> None:
        page = htmldoc.inject_overlay(self._read_document(path), entry["id"])
        self._send(HTTPStatus.OK, page.encode("utf-8"), "text/html; charset=utf-8")

    def _with_live(self, item: dict[str, Any], session: str = "") -> dict[str, Any]:
        board = self.server.sender.board
        live = {**item, "listening": board.listening(item["id"])}
        # Why a batch (rescan, excluded folder, Cleanup files) leaves it listed:
        # the page counts with this, it keeps no copy of the rule. A waiter of
        # any session protects the document, whichever session it is.
        live["protected"] = registry.protection(live)
        if session:
            # The hook asks for one session: a waiter of another one does not count.
            live["listening"] = board.listening(item["id"], session)
        return live

    def _client_alive(self) -> bool:
        """False once the client of this held request has gone away.

        The request body has been read and the client sends nothing else
        while it waits: the socket becoming readable means EOF (or a reset).
        """
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return True
            return self.connection.recv(1, socket.MSG_PEEK) != b""
        except OSError:
            return False

    def _wait(self, doc_id: str) -> None:
        registry.get(doc_id)
        body = self._body()
        body = body if isinstance(body, dict) else {}
        session = str(body.get("session") or "")
        session = session if listeners_session_ok(session) else ""
        cwd = str(body.get("cwd") or "")
        cwd = cwd if cwd.startswith("/") and Path(cwd).is_dir() else ""
        waiter = self.server.sender.board.wait(doc_id, session, cwd, self._client_alive,
                                               self.server.wait_hold)
        self._json(HTTPStatus.OK, {"prompt": waiter.prompt if waiter else None})

    def _api(self, method: str, rest: list[str], query: dict[str, list[str]]) -> None:
        if not rest:
            if method != "GET":
                raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "GET only")
            docs = [self._with_live(d) for d in registry.summary()]
            groups = registry.group_by_session(docs, claude.title, config.workspace())
            open_ids = inbox.open_session_ids()
            for group in groups:
                group["open"] = group["session_id"] in open_ids
                group["resumable"] = claude.resumable(group["session_id"])
                group["last_active"] = claude.last_active(group["session_id"])
            return self._json(HTTPStatus.OK, {"port": self.server.port, "docs": docs,
                                              "sessions": groups, "stale": self.server.stale,
                                              "version": __version__,
                                              "cleanup_after_days": cleanup.after_days()})
        doc_id, action = rest[0], (rest[1] if len(rest) > 1 else "")
        if len(rest) > 2:
            raise Refused(HTTPStatus.NOT_FOUND, "not found")
        if not action:
            if method == "GET":
                items = [d for d in registry.summary() if d["id"] == doc_id]
                if not items:
                    raise registry.UnknownDocument(f"no document {doc_id!r}")
                session = query.get("session", [""])[0]
                return self._json(HTTPStatus.OK, self._with_live(items[0], session))
            if method == "DELETE":
                delete = query.get("delete", ["0"])[0] in ("1", "true", "yes")
                entry = registry.forget(doc_id, delete_file=delete)
                log.info("forgot %s (%s)%s", doc_id, entry["path"],
                         ", file deleted" if delete else "")
                return self._json(HTTPStatus.OK, {"forgotten": doc_id,
                                                  "deleted": delete})
        if action == "annotations":
            if method == "GET":
                registry.get(doc_id)
                return self._json(HTTPStatus.OK,
                                  {"annotations": registry.list_annotations(doc_id)})
            if method == "PUT":
                items = registry.replace_annotations(doc_id, self._body())
                return self._json(HTTPStatus.OK, {"annotations": items})
        if method == "POST" and action in ("send", "new-session"):
            result = self.server.sender.dispatch(doc_id, fresh=action == "new-session")
            return self._json(HTTPStatus.OK, {**result, "message": sender.describe(result)})
        if method == "POST" and action == "resend":
            result = self.server.sender.resend(doc_id)
            return self._json(HTTPStatus.OK, {**result, "message": sender.describe(result)})
        if method == "POST" and action == "wait":
            return self._wait(doc_id)
        if method == "POST" and action == "message":
            body = self._body()
            text = body.get("text") if isinstance(body, dict) else None
            result = self.server.sender.message(doc_id, text)
            return self._json(HTTPStatus.OK, {**result, "message": sender.describe(result)})
        if method == "POST" and action == "session":
            return self._attach(doc_id)
        if action == "baseline":
            return self._baseline(method, doc_id)
        if method == "POST" and action == "open":
            registry.get(doc_id)
            url = f"{self.server.base_url()}/docs/{doc_id}"
            return self._json(HTTPStatus.OK, {"url": url,
                                              "opener": browser.open_url(url)})
        raise Refused(HTTPStatus.NOT_FOUND, "not found")

    def _baseline(self, method: str, doc_id: str) -> None:
        entry = registry.get(doc_id)
        if method == "GET":
            reference = registry.read_baseline(doc_id)
            if reference is None or not entry.get("baseline_at"):
                raise Refused(HTTPStatus.NOT_FOUND, "no reference: nothing was sent yet")
            current = self._read_document(Path(entry["path"]))
            return self._json(HTTPStatus.OK, {"reference": reference, "current": current,
                                              "at": entry["baseline_at"]})
        if method == "POST":
            stamp = registry.now_iso()
            missing = registry.take_baseline(doc_id, stamp)
            if missing:
                raise registry.RegistryError(missing)
            log.info("%s marked as read from the page", doc_id)
            return self._json(HTTPStatus.OK, {"at": stamp})
        raise Refused(HTTPStatus.METHOD_NOT_ALLOWED, "GET or POST")

    def _attach(self, doc_id: str) -> None:
        body = self._body()
        body = body if isinstance(body, dict) else {}
        entry = registry.attach(doc_id, body.get("session"), body.get("cwd"))
        session, name = entry["session_id"], entry.get("title") or entry["path"]
        if session:
            label = claude.title(session) or f"session {session[:8]}"
            message = f"{name} attached to {label}: Send to session reaches it now."
            log.info("%s attached to session %s from the web page", doc_id, session)
        else:
            message = f"{name} detached: it waits among the documents without a session."
            log.info("%s detached from its session from the web page", doc_id)
        self._json(HTTPStatus.OK, {"doc": entry, "message": message})


def excluded_message(folder: str, gone: int, kept: int) -> str:
    """What the page and the command line say after an exclusion."""
    text = f"Excluded: {folder}. {gone} document(s) under it unmanaged (the files stay)"
    if kept:
        text += f"; {kept} kept, protected (a session listens or is on it, or notes wait to be sent)"
    return text + "."


def listeners_session_ok(session: str) -> bool:
    """A Claude Code session id as `annotate wait` sends it, or nothing."""
    return bool(session) and len(session) <= 64 and \
        session.replace("-", "").isalnum()


def make_server(cfg: Config, *, port: int | None = None,
                send: sender.Sender | None = None) -> AnnotateServer:
    try:
        return AnnotateServer(("127.0.0.1", cfg.port if port is None else port),
                              cfg, send or sender.Sender(cfg))
    except OSError as exc:
        raise ServerError(f"cannot listen on 127.0.0.1:{cfg.port}: {exc}") from exc


class _Stop:
    """Set by the signal handler. A plain attribute, no lock: a handler that
    takes a lock can deadlock when a second signal interrupts it
    (remarkable-sync, 2026-09-15, `Event.set()` re-entered)."""
    requested = False


def serve(cfg: Config) -> int:
    srv = make_server(cfg)

    def on_signal(signum: int, frame: FrameType | None) -> None:
        _Stop.requested = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    worker = threading.Thread(target=srv.serve_forever, name="http", daemon=True)
    worker.start()
    scan_stop = threading.Event()
    threading.Thread(target=scanner.run, args=(scan_stop,),
                     kwargs={"listening": srv.sender.board.listening}, name="scan",
                     daemon=True).start()
    threading.Thread(target=sync.run, args=(scan_stop,), name="sync",
                     daemon=True).start()
    log.info("annotate daemon listening on %s", srv.base_url())
    while not _Stop.requested:
        time.sleep(0.2)
    # From here on, a late signal must not kill the interpreter while it
    # finalises (default action restored by CPython at shutdown).
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    scan_stop.set()
    srv.shutdown()
    srv.server_close()
    log.info("annotate daemon stopped")
    return 0
