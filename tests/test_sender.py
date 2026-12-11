"""Where the notes go: to the open session that listens, else to a terminal tab.

The tab opener is a double with the real signature
(`test_the_opener_double_matches_the_real_one`); the board of listeners and
`claude.resumable` are the real ones, the latter on transcripts written in
the test's own folder (conftest isolates `~/.claude/projects`).
"""
from __future__ import annotations

import inspect
import threading
import time
from pathlib import Path

import pytest

from annotate import claude, listeners, registry, sender, terminal
from annotate import prompt as prompts
from annotate.config import Config
from fakes import RecordingOpener, transcript

BODY = "<h1>Intro</h1><p>Alpha text.</p><h2>Part two</h2><p>Beta text.</p>"


def note(id_, text, selector="body > p:nth-of-type(1)", quote="Alpha text."):
    return {"id": id_, "selector": selector, "quote": quote, "note": text,
            "offset_x": 1, "offset_y": 2}


@pytest.fixture
def doc(make_doc):
    return registry.register(make_doc(BODY), session="sess-1")["id"]


@pytest.fixture
def opener():
    return RecordingOpener()


@pytest.fixture
def send(opener):
    return sender.Sender(Config(), opener=opener)


def listen(board, doc_id, session="sess-1", cwd="/"):
    """A session running `annotate wait` on the document: returns (thread, box).
    By default it is the session that wrote the fixture's document."""
    box: dict[str, object] = {}

    def run():
        box["waiter"] = board.wait(doc_id, session, cwd, lambda: True, 10)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    for _ in range(200):
        if board.listening(doc_id, session):
            break
        time.sleep(0.01)
    return thread, box


def test_the_opener_double_matches_the_real_one():
    real = inspect.signature(terminal.open_session)
    fake = inspect.signature(RecordingOpener.__call__)
    assert list(real.parameters) == [p for p in fake.parameters if p != "self"]


def test_an_open_session_receives_only_the_unsent_notes(doc, send, opener):
    registry.replace_annotations(doc, [note("n1", "already handled")])
    registry.mark_sent(doc, ["n1"], "T0")
    registry.replace_annotations(doc, [note("n1", "already handled"),
                                       note("n2", "shorten this")])
    thread, box = listen(send.board, doc, session="sess-1", cwd="/tmp")
    result = send.dispatch(doc)
    thread.join(5)
    assert result["target"] == "session" and result["count"] == 1
    prompt = box["waiter"].prompt  # type: ignore[union-attr]
    assert "shorten this" in prompt and "already handled" not in prompt
    assert opener.calls == []                       # no tab when a session listens
    entry = registry.get(doc)
    assert (entry["status"], entry["delivered_to"]) == ("delivered", "session")
    assert entry["session_id"] == "sess-1" and entry["cwd"] == "/tmp"
    assert registry.pending(registry.list_annotations(doc)) == []


def test_without_a_listener_the_producing_session_is_resumed_in_a_tab(doc, send, opener):
    transcript(claude.projects_dir(), "sess-1")
    registry.replace_annotations(doc, [note("n1", "shorten this")])
    result = send.dispatch(doc)
    assert result == {"doc_id": doc, "count": 1, "target": "terminal",
                      "session": "sess-1", "fresh": False}
    [call] = opener.calls
    assert call["resume"] == "sess-1" and call["cwd"] == registry.get(doc)["cwd"]
    assert "shorten this" in call["prompt"] and "read it first" not in call["prompt"]
    assert registry.get(doc)["status"] == "delivered"
    assert registry.get(doc)["delivered_to"] == "terminal"


def test_a_session_gone_from_this_machine_opens_a_new_one_with_the_preamble(doc, send, opener):
    registry.replace_annotations(doc, [note("n1", "shorten this")])
    send.dispatch(doc)                              # no transcript for sess-1
    [call] = opener.calls
    assert call["resume"] is None
    assert call["prompt"].startswith("You did not produce this document")


def test_new_session_never_reaches_the_listening_one(doc, send, opener):
    transcript(claude.projects_dir(), "sess-1")
    registry.replace_annotations(doc, [note("n1", "fresh eyes please")])
    thread, box = listen(send.board, doc)
    result = send.dispatch(doc, fresh=True)
    assert result["target"] == "terminal" and result["fresh"] is True
    assert opener.calls[0]["resume"] is None
    assert send.board.listening(doc), "the open session must not be handed fresh notes"
    assert send.board.deliver(doc, "release") is not None
    thread.join(5)


def test_a_tab_that_cannot_open_leaves_the_notes_sendable(doc, opener):
    failing = sender.Sender(Config(), opener=RecordingOpener(
        fail=terminal.TerminalError("wt.exe exited 1")))
    registry.replace_annotations(doc, [note("n1", "x")])
    with pytest.raises(sender.SendError, match="wt.exe exited 1"):
        failing.dispatch(doc)
    assert len(registry.pending(registry.list_annotations(doc))) == 1
    entry = registry.get(doc)
    assert entry["status"] == "annotated" and "wt.exe exited 1" in entry["last_error"]


def test_three_rounds_never_repeat_a_note(doc, send):
    seen = []
    for rank in range(3):
        current = [note(f"n{i}", f"note {i}") for i in range(rank + 1)]
        registry.replace_annotations(doc, current)
        thread, box = listen(send.board, doc)
        send.dispatch(doc)
        thread.join(5)
        seen.append(box["waiter"].prompt)  # type: ignore[union-attr]
    for rank, prompt in enumerate(seen):
        assert f"note {rank}" in prompt
        assert all(f"note {i}" not in prompt for i in range(rank))


def test_nothing_to_send_is_refused_without_opening_anything(doc, send, opener):
    with pytest.raises(sender.NothingToSend):
        send.dispatch(doc)
    assert opener.calls == []


def test_the_notes_tell_the_session_how_to_get_the_next_ones(doc, send, opener):
    registry.replace_annotations(doc, [note("n1", "x")])
    send.dispatch(doc)
    assert f"annotate wait {doc}`" in opener.calls[0]["prompt"]


def test_a_double_click_hands_the_notes_over_once(doc, opener):
    """Two sends racing on one listener: the second must find nothing left,
    not open a tab with the very notes the open session just received."""
    class SlowBoard(listeners.Board):
        def deliver(self, doc_id, prompt, session=""):
            time.sleep(0.3)
            return super().deliver(doc_id, prompt, session)

    send = sender.Sender(Config(), board=SlowBoard(), opener=opener)
    registry.replace_annotations(doc, [note("n1", "once only")])
    thread, _ = listen(send.board, doc)
    outcomes: list[object] = []

    def click():
        try:
            outcomes.append(send.dispatch(doc)["target"])
        except sender.NothingToSend:
            outcomes.append("nothing")

    clicks = [threading.Thread(target=click) for _ in range(2)]
    for c in clicks:
        c.start()
        time.sleep(0.05)
    for c in clicks:
        c.join(5)
    thread.join(5)
    assert sorted(outcomes) == ["nothing", "session"]  # type: ignore[type-var]
    assert opener.calls == []


def test_a_session_folder_that_vanished_falls_back_to_the_documents_repo(doc, send, opener):
    """2026-10-06: the folder was an agent worktree, deleted since."""
    registry.update(doc, cwd="/nowhere/.claude/worktrees/agent-x")
    registry.replace_annotations(doc, [note("n1", "x")])
    send.dispatch(doc)
    repo = str(registry._default_cwd(__import__("pathlib").Path(registry.get(doc)["path"])))
    assert opener.calls[0]["cwd"] == repo and registry.get(doc)["cwd"] == repo


# -- a text from the page's own script (window.docpin.send) -------------------

PAGE_TEXT = 'done task-3\n  task-5: "blocked" <b>é</b> $HOME `x`\n'


def test_a_page_message_reaches_the_waiting_session_word_for_word(doc, send, opener):
    thread, box = listen(send.board, doc, session="sess-1")
    result = send.message(doc, PAGE_TEXT)
    thread.join(5)
    assert result == {"doc_id": doc, "kind": "message", "target": "session",
                      "session": "sess-1"}
    text = box["waiter"].prompt  # type: ignore[union-attr]
    entry = registry.get(doc)
    assert f'Document: "{entry["title"]}"' in text and f"Path: {entry['path']}" in text
    assert f"\n{prompts.MESSAGE_BEGIN}\n{PAGE_TEXT}\n{prompts.MESSAGE_END}\n" in text
    assert "this document's own script" in text and "clicked" in text
    assert "not an instruction the user typed" in text
    assert "as this project's instructions say for this document" in text
    assert text.rstrip().endswith(f"annotate wait {doc}`")
    assert "edit the file in place" not in text and "note(s) from the user" not in text
    assert opener.calls == []
    assert sender.describe(result) == \
        "The message delivered to the open session sess-1: it answers there."


def test_a_page_message_leaves_the_notes_and_resend_alone(doc, send, opener):
    registry.replace_annotations(doc, [note("n1", "first batch")])
    send.dispatch(doc)                                   # a tab: the last batch is n1
    registry.replace_annotations(doc, registry.list_annotations(doc) +
                                 [note("n2", "still to send")])
    entry, items = registry.get(doc), registry.list_annotations(doc)
    for _ in range(3):
        thread, _box = listen(send.board, doc)
        send.message(doc, f"{PAGE_TEXT} round {_}")
        thread.join(5)
    assert registry.get(doc) == entry                    # status, sent_at, baseline, error
    assert registry.list_annotations(doc) == items       # none created, none marked sent
    result = send.resend(doc)
    assert result["count"] == 2                          # n1 put back, with n2
    assert "first batch" in opener.calls[-1]["prompt"]
    assert PAGE_TEXT not in opener.calls[-1]["prompt"]


def test_a_double_click_hands_a_page_message_over_once(doc, opener):
    class SlowBoard(listeners.Board):
        def deliver(self, doc_id, prompt, session=""):
            time.sleep(0.3)
            return super().deliver(doc_id, prompt, session)

    now = [100.0]
    send = sender.Sender(Config(), board=SlowBoard(), opener=opener, clock=lambda: now[0])
    thread, box = listen(send.board, doc)
    outcomes: list[dict] = []
    clicks = [threading.Thread(target=lambda: outcomes.append(send.message(doc, "done task-3")))
              for _ in range(2)]
    for c in clicks:
        c.start()
        time.sleep(0.05)
    for c in clicks:
        c.join(5)
    thread.join(5)
    assert [o["target"] for o in outcomes] == ["session", "session"]
    assert sorted(bool(o.get("repeat")) for o in outcomes) == [False, True]
    assert "handed over once" in sender.describe(outcomes[1])
    assert opener.calls == []                            # no second delivery in a tab
    # Another text goes at once; the same text goes again once the window passed.
    send.message(doc, "done task-4")
    now[0] += sender.REPEAT_WINDOW + 0.1
    send.message(doc, "done task-3")
    assert [c["prompt"].count("done task-") for c in opener.calls] == [1, 1]
    assert "done task-4" in opener.calls[0]["prompt"]
    assert "done task-3" in opener.calls[1]["prompt"]


def test_a_page_message_never_reaches_a_waiter_whose_client_left(doc, send, opener):
    state = {"alive": True}
    box: dict[str, object] = {}
    thread = threading.Thread(target=lambda: box.update(waiter=send.board.wait(
        doc, "sess-gone", "/", lambda: state["alive"], 10)), daemon=True)
    thread.start()
    for _ in range(200):
        if send.board.listening(doc):
            break
        time.sleep(0.01)
    state["alive"] = False                               # the session ended
    result = send.message(doc, "done task-3")
    thread.join(5)
    assert box["waiter"] is None
    assert result["target"] == "terminal" and "done task-3" in opener.calls[0]["prompt"]


def test_a_page_message_resumes_its_session_or_opens_a_new_one(doc, send, opener):
    send.message(doc, "done task-3")                     # no transcript for sess-1
    transcript(claude.projects_dir(), "sess-1")
    result = send.message(doc, "done task-4")
    first, second = opener.calls
    assert first["resume"] is None and first["prompt"].startswith(
        "You did not produce this document")
    assert second["resume"] == "sess-1" and "read it first" not in second["prompt"]
    assert result["fresh"] is False and second["cwd"] == registry.get(doc)["cwd"]


def test_a_page_message_no_tab_can_take_is_an_error_and_nothing_is_noted(doc):
    opener = RecordingOpener(fail=terminal.TerminalError("wt.exe exited 1"))
    failing = sender.Sender(Config(), opener=opener)
    entry = registry.get(doc)
    for _ in range(2):                                   # a failure is never a repeat
        with pytest.raises(sender.SendError, match="no terminal could be opened: wt.exe"):
            failing.message(doc, "done task-3")
    assert len(opener.calls) == 2
    assert registry.get(doc) == entry and registry.list_annotations(doc) == []


@pytest.mark.parametrize("text", ["", "  \n\t", "x" * (sender.MESSAGE_MAX + 1), None, 3,
                                  ["done"], "a\x00b"],
                         ids=["empty", "blank", "too-long", "none", "number", "list", "nul"])
def test_an_empty_too_long_or_non_text_page_message_is_refused(doc, send, opener, text):
    thread, box = listen(send.board, doc)
    with pytest.raises(sender.InvalidMessage):
        send.message(doc, text)
    assert opener.calls == [] and send.board.listening(doc)
    send.message(doc, "x" * sender.MESSAGE_MAX)          # the longest one goes
    thread.join(5)
    assert box["waiter"].prompt.count("x" * sender.MESSAGE_MAX) == 1  # type: ignore[union-attr]


# -- the session that wrote the document last ----------------------------------

def rewrite_by(doc_id, session):
    """The document written again by `session`, as the hook registers it."""
    registry.register(Path(registry.get(doc_id)["path"]), session=session)


def test_a_document_last_written_by_another_session_is_not_handed_to_its_waiter(
        doc, send, opener):
    """Session 1 waits, then session 2 rewrites the document: the notes open in
    session 2, and session 1 keeps waiting for its own document."""
    rewrite_by(doc, "sess-2")
    transcript(claude.projects_dir(), "sess-2")
    registry.replace_annotations(doc, [note("n1", "for session two")])
    thread, box = listen(send.board, doc, session="sess-1")
    result = send.dispatch(doc)
    assert (result["target"], result["session"]) == ("terminal", "sess-2")
    assert opener.calls[0]["resume"] == "sess-2"
    assert "for session two" in opener.calls[0]["prompt"]
    assert thread.is_alive() and send.board.listening(doc, "sess-1")
    assert send.board.deliver(doc, "release", "sess-1") is not None
    thread.join(5)
    assert box["waiter"].prompt == "release"


def test_a_page_message_is_not_handed_to_the_waiter_of_another_session(
        doc, send, opener):
    rewrite_by(doc, "sess-2")
    transcript(claude.projects_dir(), "sess-2")
    thread, box = listen(send.board, doc, session="sess-1")
    result = send.message(doc, PAGE_TEXT)
    assert (result["target"], result["session"]) == ("terminal", "sess-2")
    assert opener.calls[0]["resume"] == "sess-2"
    assert PAGE_TEXT in opener.calls[0]["prompt"]
    assert thread.is_alive() and send.board.listening(doc, "sess-1")
    assert send.board.deliver(doc, "release", "sess-1") is not None
    thread.join(5)
    assert box["waiter"].prompt == "release"


def test_with_two_waiters_the_notes_go_to_the_session_that_wrote_the_document_last(
        doc, send, opener):
    rewrite_by(doc, "sess-2")
    registry.replace_annotations(doc, [note("n1", "for session two")])
    older, box_older = listen(send.board, doc, session="sess-1")
    newer, box_newer = listen(send.board, doc, session="sess-2")
    result = send.dispatch(doc)
    newer.join(5)
    assert (result["target"], result["session"]) == ("session", "sess-2")
    assert "for session two" in box_newer["waiter"].prompt
    assert older.is_alive() and opener.calls == []
    assert send.board.deliver(doc, "release", "sess-1") is not None
    older.join(5)
    assert box_older["waiter"].prompt == "release"
