"""What this machine knows about a Claude Code conversation.

`resumable(session)` decides whether the terminal tab resumes the producing
session (`claude --resume <id>`) or opens a new one with a "read the document
first" preamble. Asking `claude --resume` and reading its error is not an
option any more: the tab is interactive, and a session that is gone would
leave the user in front of "No conversation found" instead of their notes.

The criterion is MEASURED, not guessed (remarkable-sync, 2026-09-15, Claude
Code 2.1.272, `rmpapier/transfert.py`): a transcript
`~/.claude/projects/<folder>/<id>.jsonl` is resumed from any folder as soon as
it holds one `user` or `assistant` line, in the compact form Claude Code
writes (`"type":"user"`, no space after the colon); an empty transcript, or
one reduced to its title line, is refused. The folder of the transcript does
not matter, so every project folder is searched.

The same criterion decides which conversations `sessions()` offers the index
page, where the user attaches a document to one (registry.attach).
"""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from . import inbox

MARKERS = ('"type":"user"', '"type":"assistant"')
SESSION_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z-]{0,63}$")


class ClaudeError(Exception):
    """A conversation cannot be renamed or removed as asked: a malformed id, a
    title that cannot be written, a path that cannot be removed. The daemon
    answers 400."""


class SessionOpen(ClaudeError):
    """The session has a live process. That process rewrites its transcript and
    writes its own title line into it while it runs: nothing is appended to it
    and nothing is removed from it. The daemon answers 409."""


class NoConversation(ClaudeError):
    """No transcript of this session on this machine, so nothing to rename. The
    daemon answers 404."""


def projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def claude_dir() -> Path:
    """Claude Code's own folder (`~/.claude`), where `file-history` and
    `session-env` hang from each conversation id. Derived from `projects_dir`,
    so that a test which redirects the projects redirects all of it."""
    return projects_dir().parent


def _holds_a_message(transcript: Path) -> bool:
    """One `user` or `assistant` line, read line by line until the first one:
    a live transcript weighs up to 60 MB (measured 2026-10-08), and its first
    message comes within its first lines."""
    markers = tuple(m.encode("ascii") for m in MARKERS)
    try:
        with transcript.open("rb") as handle:
            return any(marker in line for line in handle for marker in markers)
    except OSError:
        return False


def resumable(session: str) -> bool:
    """True if `claude --resume <session>` would find the conversation here."""
    if not session or not SESSION_ID.match(session):
        return False
    return any(_holds_a_message(t) for t in projects_dir().glob(f"*/{session}.jsonl"))


# -- who wrote a file, and what a session is called ---------------------------

TITLE_KINDS = (('"type":"custom-title"', "customTitle"), ('"type":"ai-title"', "aiTitle"))
# A tool call is recorded when the model emits it, the file is written when it
# runs: the call precedes the write, by the length of the command at most.
WRITE_SLACK = 5.0
WRITE_WINDOW = 3600.0


def transcript_of(session: str) -> Path | None:
    if not session or not SESSION_ID.match(session):
        return None
    found = sorted(projects_dir().glob(f"*/{session}.jsonl"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    return found[0] if found else None


def last_active(session: str) -> float | None:
    """The date of the session's latest transcript (epoch seconds), whichever project
    folder it was last written in. None for a malformed id, which a glob character
    would otherwise match on other files, and for a session with no transcript here."""
    if not session or not SESSION_ID.match(session):
        return None
    stamps: list[float] = []
    for transcript in projects_dir().glob(f"*/{session}.jsonl"):
        try:
            stamps.append(transcript.stat().st_mtime)
        except OSError:
            continue
    return max(stamps) if stamps else None


class _Titles:
    """Session titles, read INCREMENTALLY: a live transcript grows by megabytes
    and the tray asks every few seconds; only what was appended is read."""

    def __init__(self) -> None:
        self._seen: dict[Path, tuple[int, str, str]] = {}   # offset, custom, ai

    def get(self, session: str) -> str:
        path = transcript_of(session)
        if path is None:
            return ""
        offset, custom, ai = self._seen.get(path, (0, "", ""))
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read()
        except OSError:
            return custom or ai
        end = chunk.rfind(b"\n") + 1          # a half-written last line waits
        for raw in chunk[:end].splitlines():
            line = raw.decode("utf-8", "replace")
            for marker, key in TITLE_KINDS:
                if marker in line:
                    try:
                        value = json.loads(line).get(key)
                    except ValueError:
                        continue
                    if isinstance(value, str) and value.strip():
                        if key == "customTitle":
                            custom = value.strip()
                        else:
                            ai = value.strip()
        self._seen[path] = (offset + end, custom, ai)
        return custom or ai


_titles = _Titles()


def title(session: str) -> str:
    """The name the user sees for a session: its /rename title, else the
    title Claude Code generated, else ""."""
    return _titles.get(session)


# -- the conversations a document can be attached to --------------------------

# How many conversations the index page offers, open ones always included.
# Measured 2026-10-08 on the author's machine: 153 transcripts, 17 of them
# active in the last 7 days; the 50 most recent weigh 157 MB, and reading
# their titles takes 0.4 s the first time, 0.03 s afterwards (incremental).
# Every transcript would be twice the bytes for conversations nobody looks for.
SESSION_LIMIT = 50

_cwds: dict[Path, str] = {}


def cwd_of(transcript: Path) -> str:
    """The folder the conversation started in: the `cwd` of the first line
    that carries one (the same field `writer_of` reads), or "". Read once per
    transcript: the first line never changes."""
    if transcript in _cwds:
        return _cwds[transcript]
    try:
        with transcript.open("rb") as handle:
            for raw in handle:
                if b'"cwd":"' not in raw:
                    continue
                try:
                    value = json.loads(raw).get("cwd")
                except (ValueError, AttributeError):
                    continue
                if isinstance(value, str) and value.startswith("/"):
                    _cwds[transcript] = value
                    return value
    except OSError:
        pass
    return ""


def session_cwd(session: str) -> str:
    """The folder a session started in, from its latest transcript, or ""."""
    path = transcript_of(session)
    return cwd_of(path) if path else ""


def sessions(limit: int = SESSION_LIMIT) -> list[dict[str, Any]]:
    """The conversations of this machine a document can be attached to.

    Each one is `{id, title, cwd, last_active, open}`: `title` as `title()`
    gives it, `cwd` the folder it started in, `last_active` the date of its
    transcript (epoch seconds), `open` whether a live process of it has an
    inbox (inbox.open_session_ids, the test the sender applies before
    posting into it).

    - A conversation is a transcript `<projects>/<folder>/<id>.jsonl` that
      `claude --resume` would find (`resumable`). Subagent transcripts
      (`<folder>/<id>/subagents/*.jsonl`) carry their parent's session and
      are no conversation of their own. Two guards keep them out, each one
      covering the other: the pattern below does not descend there, and
      `resumable` only looks one folder deep.
    - Open ones first, then the most recently active first.
    - At most `limit` (SESSION_LIMIT) of them, open ones always included: a
      user can have hundreds of transcripts, and each title is read once.
    """
    open_ids = inbox.open_session_ids()
    latest: dict[str, float] = {}
    for transcript in projects_dir().glob("*/*.jsonl"):
        session = transcript.stem
        if not SESSION_ID.match(session):
            continue
        try:
            mtime = transcript.stat().st_mtime
        except OSError:
            continue
        latest[session] = max(mtime, latest.get(session, mtime))
    ordered = sorted(latest.items(), key=lambda kv: (kv[0] not in open_ids, -kv[1]))
    found: list[dict[str, Any]] = []
    for session, mtime in ordered:
        is_open = session in open_ids
        if len(found) >= limit and not is_open:
            break
        if not resumable(session):
            continue
        found.append({"id": session, "title": title(session), "cwd": session_cwd(session),
                      "last_active": mtime, "open": is_open})
    return found


def _stamp(text: str) -> float | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def writer_of(path: Path, mtime: float) -> tuple[str, str] | None:
    """(session id, working directory) of the session that wrote `path`.

    For documents the hook did not see: written by Bash (`cp` from a
    scratchpad, a script), often by a subagent (measured 2026-10-05: an agent
    composed the timeline in its scratchpad and copied it into `docs/`). The
    answer is the LATEST tool call naming the file by its basename, made at
    most `WRITE_SLACK` after the write and `WRITE_WINDOW` before it. Later
    calls only read it (`ls`, a review) and must not claim it. Subagent
    transcripts carry the parent's `sessionId`, which is the conversation
    the user can see.
    """
    name = path.name
    root = projects_dir()
    candidates = [*root.glob("*/*.jsonl"), *root.glob("*/*/subagents/*.jsonl")]
    best: tuple[float, str, str] | None = None
    for transcript in candidates:
        try:
            if transcript.stat().st_mtime < mtime - WRITE_SLACK:
                continue
            handle = transcript.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if name not in line or '"tool_use"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                when = _stamp(entry.get("timestamp"))
                if when is None or not mtime - WRITE_WINDOW <= when <= mtime + WRITE_SLACK:
                    continue
                content = (entry.get("message") or {}).get("content") or []
                if not any(isinstance(c, dict) and c.get("type") == "tool_use"
                           and name in json.dumps(c.get("input"), ensure_ascii=False)
                           for c in content):
                    continue
                session = str(entry.get("sessionId") or "")
                if SESSION_ID.match(session) and (best is None or when > best[0]):
                    best = (when, session, str(entry.get("cwd") or ""))
    return (best[1], best[2]) if best else None


# -- what a conversation leaves on disk, and the two changes that Cleanup session
#    and Rename make to it ---------------------------------------------------------

TITLE_MAX = 200


def history_paths(session: str) -> list[Path]:
    """Everything a conversation leaves on this machine, sorted: its transcript
    (what `claude --resume` lists), the folder beside the transcript (subagents,
    tool results), and its `file-history` and `session-env` folders under
    `claude_dir()`. A symbolic link counts, even a dangling one. Nothing for a
    malformed id."""
    if not session or not SESSION_ID.match(session):
        return []
    root = claude_dir()
    candidates = [
        *projects_dir().glob(f"*/{session}.jsonl"),
        *projects_dir().glob(f"*/{session}"),
        root / "file-history" / session,
        root / "session-env" / session,
    ]
    return sorted(p for p in candidates if p.exists() or p.is_symlink())


def refuse_if_open(session: str, action: str) -> None:
    """Raise SessionOpen if a live process of `session` holds its inbox: the test
    `inbox.open_session_ids` behind the page's "open". `action` completes the
    message the user reads, "close it before ..."."""
    if session in inbox.open_session_ids():
        raise SessionOpen(f"session {session[:8]} is open in a terminal: "
                          f"close it before {action}")


def remove_history(session: str) -> list[str]:
    """Remove every path `history_paths` lists, and return them. A symbolic link
    is unlinked, never followed: what it points to stays. Refused for an open
    session (SessionOpen): its process would write the transcript back."""
    refuse_if_open(session, "removing its conversation")
    removed: list[str] = []
    for path in history_paths(session):
        try:
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)
        except OSError as exc:
            raise ClaudeError(f"cannot remove {path}: {exc}") from exc
        removed.append(str(path))
    return removed


def _ends_with_newline(path: Path) -> bool:
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            return True
        handle.seek(-1, os.SEEK_END)
        return handle.read(1) == b"\n"


def rename(session: str, title: object) -> str:
    """Give `session` the title `/rename` gives it: one line appended to its
    transcript, in the form Claude Code writes (measured 2026-12-14 with Claude
    Code 2.1.346: `"type":"custom-title"`, compact JSON, accents not escaped;
    `title` reads exactly this line). Returns the title kept, stripped.

    Refused for an open session (SessionOpen): the process of an open session
    rewrites its transcript and writes its own title line into it while it runs,
    so an append from here could interleave with its writes. A session with no
    transcript here is NoConversation: there is nothing to rename."""
    if not session or not SESSION_ID.match(session):
        raise ClaudeError(f"{session!r} is not a session id")
    if not isinstance(title, str):
        raise ClaudeError("the title must be a string")
    text = title.strip()
    if not text:
        raise ClaudeError("the title is empty")
    if len(text) > TITLE_MAX:
        raise ClaudeError(f"the title is longer than {TITLE_MAX} characters")
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ClaudeError("the title holds a control character (a line break, a tab)")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ClaudeError("the title is not text: it holds a lone surrogate") from exc
    refuse_if_open(session, "renaming it")
    path = transcript_of(session)
    if path is None:
        raise NoConversation(f"no conversation {session} on this machine: nothing to rename")
    line = json.dumps({"type": "custom-title", "customTitle": text, "sessionId": session},
                      ensure_ascii=False, separators=(",", ":")) + "\n"
    prefix = "" if _ends_with_newline(path) else "\n"
    with path.open("ab") as handle:
        handle.write((prefix + line).encode("utf-8"))
    return text
