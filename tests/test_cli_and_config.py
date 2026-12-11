from __future__ import annotations

import json
import socket
import threading

import pytest

from annotate import browser, cli, config, registry, sender, server
from fakes import RecordingOpener


def test_config_precedence_env_over_file_over_default(tmp_path, monkeypatch):
    assert config.load_config() == config.Config()
    path = tmp_path / "annotate-config.toml"
    path.write_text('port = 9001\nclaude_bin = "/opt/c"\n')
    assert config.load_config() == config.Config(9001, "/opt/c")
    monkeypatch.setenv("ANNOTATE_PORT", "9002")
    assert config.load_config().port == 9002


@pytest.mark.parametrize("value", ["0", "70000", "abc", "true"])
def test_invalid_ports_are_refused(monkeypatch, value):
    monkeypatch.setenv("ANNOTATE_PORT", value)
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_register_list_forget(make_doc, capsys, monkeypatch):
    path = make_doc("<p>x</p>", title="CLI doc")
    assert cli.main(["register", str(path), "--session", "s1"]) == 0
    out = capsys.readouterr().out
    doc_id = out.split()[0]
    assert f"http://127.0.0.1:8765/docs/{doc_id}" in out
    assert cli.main(["list"]) == 0
    line = capsys.readouterr().out
    assert doc_id in line and "new" in line and str(path) in line
    # No daemon on the port: forget works directly.
    monkeypatch.setenv("ANNOTATE_PORT", str(_free_port()))
    assert cli.main(["forget", doc_id]) == 0
    assert registry.all_docs() == {}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_status_says_unreachable_with_exit_1(monkeypatch, capsys):
    monkeypatch.setenv("ANNOTATE_PORT", str(_free_port()))
    assert cli.main(["status"]) == 1
    assert "unreachable" in capsys.readouterr().out


@pytest.fixture
def daemon(monkeypatch):
    cfg = config.Config()
    opener = RecordingOpener()
    srv = server.make_server(cfg, port=0, send=sender.Sender(cfg, opener=opener))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANNOTATE_PORT", str(srv.port))
    srv.opener = opener  # type: ignore[attr-defined]
    yield srv
    srv.shutdown()
    srv.server_close()


def test_refresh_restarts_only_a_stale_daemon_and_says_nothing(daemon, tmp_path, monkeypatch,
                                                                capsys):
    asked: list[str] = []
    monkeypatch.setattr(server.service, "control", asked.append)
    code = tmp_path / "code"
    code.mkdir()
    (code / "registry.py").write_text("x = 1\n")
    daemon.code_dir = code
    daemon.code_at_start = server.code_fingerprint(code)
    for _ in range(3):                               # up to date: left alone, each time
        assert cli.main(["refresh"]) == 0
    assert asked == []
    (code / "registry.py").write_text("x = 22\n")    # an update landed
    assert cli.main(["refresh"]) == 0
    assert asked == ["restart"]
    # What a SessionStart hook prints goes into the session's context.
    assert capsys.readouterr() == ("", "")


def test_refresh_never_starts_a_daemon_nor_fails_a_session_start(monkeypatch, capsys):
    monkeypatch.setenv("ANNOTATE_PORT", str(_free_port()))
    monkeypatch.setenv("ANNOTATE_AUTOSTART", "1")     # as under the plugin's launcher
    started: list[object] = []
    monkeypatch.setattr(cli.service, "start_daemon", lambda: started.append(1) or "systemd")
    assert cli.main(["refresh"]) == 0
    assert started == []
    assert capsys.readouterr() == ("", "")


def test_a_daemon_systemd_did_not_start_refuses_the_refresh_quietly(daemon, tmp_path,
                                                                     monkeypatch, capsys):
    monkeypatch.delenv("INVOCATION_ID", raising=False)   # `annotate serve` by hand
    code = tmp_path / "code"
    code.mkdir()
    (code / "registry.py").write_text("x = 1\n")
    daemon.code_dir = code
    daemon.code_at_start = server.code_fingerprint(code)
    (code / "registry.py").write_text("x = 2\n")
    assert cli.main(["refresh"]) == 0
    assert capsys.readouterr() == ("", "")


def _listening(doc_id, session=""):
    for _ in range(300):
        if registry.summary() and cli._listening(config.load_config(), doc_id, session):
            return True
        threading.Event().wait(0.01)
    return False


def test_send_and_status_go_through_the_daemon(daemon, make_doc, capsys):
    doc_id = registry.register(make_doc("<p>x</p>"), session="s0")["id"]
    assert cli.main(["send", doc_id]) == 1               # nothing to send: refused
    assert "409" in capsys.readouterr().err
    registry.replace_annotations(doc_id, [{"id": "n1", "selector": "body",
                                           "quote": "x", "note": "y"}])
    assert cli.main(["send", doc_id]) == 0
    assert "opened in a terminal tab, in a NEW session" in capsys.readouterr().out
    assert cli.main(["status"]) == 0
    assert "1 delivered" in capsys.readouterr().out


def test_wait_prints_the_notes_and_exits_when_they_are_sent(daemon, make_doc, capsys,
                                                             monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "live-session-1")
    doc_id = registry.register(make_doc("<p>x</p>"), session="live-session-1")["id"]
    box: dict[str, int] = {}
    # daemon: if the notes never come, the failing test must not hang the suite
    waiting = threading.Thread(target=lambda: box.update(code=cli.main(["wait", doc_id])),
                               daemon=True)
    waiting.start()
    assert _listening(doc_id)
    registry.replace_annotations(doc_id, [{"id": "n1", "selector": "body",
                                           "quote": "x", "note": "bigger title"}])
    assert cli.main(["send", doc_id]) == 0
    waiting.join(10)
    out = capsys.readouterr().out
    assert box["code"] == 0 and "bigger title" in out
    assert "delivered to the open session live-session-1" in out
    assert registry.get(doc_id)["session_id"] == "live-session-1"


def test_wait_outlives_a_daemon_that_is_not_there_yet(make_doc, monkeypatch, capsys):
    """A daemon restart must not wake the session up with an error."""
    port = _free_port()
    monkeypatch.setenv("ANNOTATE_PORT", str(port))
    doc_id = registry.register(make_doc("<p>x</p>"))["id"]
    box: dict[str, int] = {}
    waiting = threading.Thread(
        target=lambda: box.update(code=cli.main(["wait", doc_id, "--retry", "0.05"])),
        daemon=True)
    waiting.start()
    threading.Event().wait(0.4)
    assert waiting.is_alive(), "wait gave up while the daemon was away"
    cfg = config.Config(port=port)
    srv = server.make_server(cfg, port=port, send=sender.Sender(cfg, opener=RecordingOpener()))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert _listening(doc_id)
        registry.replace_annotations(doc_id, [{"id": "n1", "selector": "body",
                                               "quote": "x", "note": "late note"}])
        srv.sender.dispatch(doc_id)
        waiting.join(10)
        assert box["code"] == 0 and "late note" in capsys.readouterr().out
    finally:
        srv.shutdown()
        srv.server_close()


def test_wait_on_an_unknown_document_fails_at_once(capsys):
    assert cli.main(["wait", "nope1234"]) == 1
    assert "nope1234" in capsys.readouterr().err


def test_register_for_the_hook_tells_the_session_to_wait_unless_one_listens(
        daemon, make_doc, capsys):
    path = make_doc("<p>x</p>")
    assert cli.main(["register", str(path), "--session", "s1", "--hook"]) == 0
    answer = json.loads(capsys.readouterr().out)
    doc_id = registry.register(path)["id"]
    context = answer["hookSpecificOutput"]["additionalContext"]
    assert answer["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert f"annotate wait {doc_id}`" in context and "run_in_background" in context
    box: dict[str, object] = {}
    waiter = threading.Thread(target=lambda: box.update(
        w=daemon.sender.board.wait(doc_id, "s1", "/", lambda: True, 10)), daemon=True)
    waiter.start()
    assert _listening(doc_id)
    assert cli.main(["register", str(path), "--hook"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    daemon.sender.board.deliver(doc_id, "release")
    waiter.join(5)


def test_a_document_rewritten_by_another_session_asks_that_session_to_wait(
        daemon, make_doc, capsys):
    """Session A waits; session B writes the document. B is told to start its
    own wait, not silenced by A's; once B waits, the hook is quiet."""
    path = make_doc("<p>x</p>")
    doc_id = registry.register(path, session="session-a")["id"]
    box: dict[str, object] = {}
    waiting_a = threading.Thread(target=lambda: box.update(a=daemon.sender.board.wait(
        doc_id, "session-a", "/", lambda: True, 10)), daemon=True)
    waiting_a.start()
    assert _listening(doc_id, "session-a")
    assert cli.main(["register", str(path), "--session", "session-b", "--hook"]) == 0
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert f"annotate wait {doc_id}`" in context
    waiting_b = threading.Thread(target=lambda: box.update(b=daemon.sender.board.wait(
        doc_id, "session-b", "/", lambda: True, 10)), daemon=True)
    waiting_b.start()
    assert _listening(doc_id, "session-b")
    assert cli.main(["register", str(path), "--hook"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    daemon.sender.board.deliver(doc_id, "release-b", "session-b")
    waiting_b.join(5)
    daemon.sender.board.deliver(doc_id, "release-a", "session-a")
    waiting_a.join(5)
    assert box["b"].prompt == "release-b" and box["a"].prompt == "release-a"


def test_open_prefers_wslview_then_cmd_then_explorer(monkeypatch):
    found = {"cmd.exe": "/w/cmd.exe", "explorer.exe": "/w/explorer.exe"}
    monkeypatch.setattr(browser.shutil, "which", lambda name: found.get(name))
    assert [c[0] for c in browser.openers("http://x")] == ["/w/cmd.exe", "/w/explorer.exe"]
    assert browser.openers("http://x")[0][1:] == ["/c", "start", "", "http://x"]
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    with pytest.raises(browser.OpenError):
        browser.open_url("http://x")


def test_register_for_the_hook_takes_only_a_document_of_a_tracked_folder(tmp_path, capsys):
    """The hook hands over every .html; `register --hook` applies the rule."""
    from annotate import folders
    ws = tmp_path / "workspace"
    inside = ws / "repo" / "docs" / "a.html"
    outside = ws / "repo" / "src" / "b.html"
    for path in (inside, outside):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<title>x</title>")
    assert cli.main(["register", str(outside), "--hook"]) == 0
    assert capsys.readouterr().out == "" and registry.all_docs() == {}
    assert cli.main(["register", str(inside), "--hook"]) == 0
    assert [d["path"] for d in registry.all_docs().values()] == [str(inside)]
    folders.add(str(ws))                                   # now: every .html under it
    assert cli.main(["register", str(outside), "--hook"]) == 0
    assert len(registry.all_docs()) == 2
    assert cli.main(["register", str(outside)]) == 0      # by hand: always


def test_a_rescan_from_the_command_line_keeps_what_a_session_waits_for(daemon, make_doc,
                                                                      capsys):
    """The command line asks the daemon which documents a session waits for."""
    import os
    waited_path = make_doc("<p>w</p>", name="w.html")
    other_path = make_doc("<p>o</p>", name="o.html")
    for path in (waited_path, other_path):
        os.utime(path, (1000.0, 1000.0))
    waited = registry.register(waited_path)["id"]
    other = registry.register(other_path)["id"]
    box: dict[str, object] = {}
    waiter = threading.Thread(target=lambda: box.update(
        w=daemon.sender.board.wait(waited, "s1", "/", lambda: True, 10)), daemon=True)
    waiter.start()
    assert _listening(waited)
    assert cli.main(["rescan", "--days", "7"]) == 0
    out = capsys.readouterr().out
    assert "1 older one(s) unmanaged" in out
    assert f"kept {waited}  (a session listens for its notes)" in out
    assert list(registry.all_docs()) == [waited] and other not in registry.all_docs()
    daemon.sender.board.deliver(waited, "release")
    waiter.join(5)


def test_cleanup_from_the_command_line_lists_and_runs_the_deletions(make_doc, capsys,
                                                                   monkeypatch):
    import time

    from annotate import cleanup
    monkeypatch.setenv("ANNOTATE_PORT", str(_free_port()))   # no daemon: nobody listens
    path = make_doc("<p>x</p>", name="orphan.html")
    registry.register(path, session="")
    registry.register(make_doc("<p>y</p>", name="owned.html"), session="s-1")
    assert cli.main(["cleanup", "--list"]) == 0
    assert capsys.readouterr().out == "no file waits for deletion\n"
    assert cli.main(["cleanup"]) == 0
    due = cleanup.day_of(time.time() + 30 * cleanup.DAY)
    assert capsys.readouterr().out.startswith(
        f"1 document(s) without a known session unmanaged; their files are deleted on {due}")
    assert cli.main(["cleanup", "--list"]) == 0
    assert capsys.readouterr().out.startswith(f"deleted on {due}  (cleaned ")
    assert cli.main(["cleanup", "--run"]) == 0                # not due: nothing deleted
    assert "0 file(s) deleted" in capsys.readouterr().out and path.exists()
    index = json.loads(registry.cleanup_path().read_text())
    index["files"][str(path)]["cleaned_at"] -= 31 * cleanup.DAY  # a month went by
    registry.cleanup_path().write_text(json.dumps(index))
    assert cli.main(["cleanup", "--run"]) == 0
    assert capsys.readouterr().out == (f"deleted {path}\n1 file(s) deleted, 0 kept (touched "
                                       f"or listed again since their cleanup, or gone)\n")
    assert not path.exists() and len(registry.all_docs()) == 1
    assert cli.main(["cleanup", "--session", "s-1", "--list"]) == 1
    assert "--session goes with the batch" in capsys.readouterr().err
    assert cli.main(["cleanup", "--session", "s-1"]) == 0     # the session's own group
    assert capsys.readouterr().out.startswith("1 document(s) of the session s-1 unmanaged")
    assert registry.all_docs() == {}


def test_register_for_the_hook_refuses_a_document_under_an_excluded_folder(
        tmp_path, capsys, monkeypatch):
    from annotate import folders
    monkeypatch.setenv("ANNOTATE_PORT", str(_free_port()))   # never the user's daemon
    app = tmp_path / "workspace" / "front" / "docs" / "app"
    page = app / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<title>App</title>")
    folders.exclude(str(app), listening=lambda doc_id: False)
    assert cli.main(["register", str(page), "--hook"]) == 0
    assert capsys.readouterr().out == "" and registry.all_docs() == {}
    assert cli.main(["is-document", str(page)]) == 1           # the eli check asks the same
    folders.unexclude(str(app.resolve()))
    assert cli.main(["register", str(page), "--hook"]) == 0
    assert [d["path"] for d in registry.all_docs().values()] == [str(page)]


def test_folders_exclude_and_unexclude_from_the_command_line(daemon, make_doc, capsys):
    """Through the daemon's list of listeners: the document a session waits
    for stays; the other one under the folder is unmanaged."""
    waited = registry.register(make_doc("<p>w</p>", name="w.html", folder="docs/app"))["id"]
    other = registry.register(make_doc("<p>o</p>", name="o.html", folder="docs/app"))["id"]
    box: dict[str, object] = {}
    waiter = threading.Thread(target=lambda: box.update(
        w=daemon.sender.board.wait(waited, "s1", "/", lambda: True, 10)), daemon=True)
    waiter.start()
    assert _listening(waited)
    app = registry.get(other)["path"].rsplit("/", 1)[0]
    assert cli.main(["folders", "exclude", app]) == 0
    out = capsys.readouterr().out
    assert f"Excluded: {app}. 1 document(s) under it unmanaged" in out
    assert f"kept {waited}  (a session listens for its notes)" in out
    assert list(registry.all_docs()) == [waited]
    assert cli.main(["folders"]) == 0
    assert f"{app}  excluded: nothing under it is a document" in capsys.readouterr().out
    assert cli.main(["folders", "unexclude", app]) == 0
    assert cli.main(["folders", "unexclude", app]) == 1
    assert "not an excluded folder" in capsys.readouterr().err
    daemon.sender.board.deliver(waited, "release")
    waiter.join(5)


def test_sessions_attach_and_detach_from_the_command_line(make_doc, capsys, tmp_path):
    """Every control of the page has its command (2026-10-08)."""
    from annotate import claude
    from fakes import conversation, register_session
    conversation(claude.projects_dir(), "s-cli", cwd=str(tmp_path), title="CLI session",
                 when=2000.0)
    conversation(claude.projects_dir(), "s-quiet", cwd="/elsewhere", when=1000.0)
    inbox_socket = tmp_path / "s.sock"
    inbox_socket.write_text("")
    register_session("s-cli", inbox_socket)
    doc = registry.register(make_doc("<p>x</p>"), session="")["id"]
    assert cli.main(["sessions"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[0].startswith("s-cli  open  ")
    assert lines[0].endswith(f"CLI session  {tmp_path}")
    assert lines[1].startswith("s-quiet        ") and "(untitled)  /elsewhere" in lines[1]
    assert cli.main(["attach", doc, "s-cli"]) == 0
    assert f"attached to s-cli (CLI session), folder {tmp_path}" in capsys.readouterr().out
    assert registry.get(doc)["session_id"] == "s-cli"
    assert cli.main(["attach", doc, "nope-1234"]) == 1
    assert "no conversation nope-1234 on this machine" in capsys.readouterr().err
    assert registry.get(doc)["session_id"] == "s-cli"
    assert cli.main(["detach", doc]) == 0
    assert registry.get(doc)["session_id"] == ""
    assert "detached" in capsys.readouterr().out


def test_folders_and_rescan_from_the_command_line(tmp_path, capsys, monkeypatch):
    import os
    monkeypatch.setenv("ANNOTATE_PORT", str(_free_port()))   # no daemon: nobody listens
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "r.html").write_text("<title>R</title>")
    assert cli.main(["folders", "add", str(reports)]) == 0
    assert cli.main(["folders"]) == 0
    listed = capsys.readouterr().out
    assert f"{reports.resolve()}  every .html" in listed and "only under a docs/" in listed
    assert cli.main(["rescan", "--folder", str(reports), "--days", "1"]) == 0
    assert "1 document(s) registered from the last 1 day(s), 0 older one(s) unmanaged" in \
        capsys.readouterr().out
    os.utime(reports / "r.html", (1000.0, 1000.0))            # now older than any window
    assert cli.main(["rescan", "--folder", str(reports), "--days", "1"]) == 0
    assert "0 document(s) registered from the last 1 day(s), 1 older one(s) unmanaged" in \
        capsys.readouterr().out
    assert registry.all_docs() == {}
    assert cli.main(["folders", "remove", str(reports.resolve())]) == 0
    assert cli.main(["folders", "remove", str(reports.resolve())]) == 1
    assert cli.main(["rescan", "--days", "0"]) == 1
    assert "not a tracked folder" in capsys.readouterr().err


def test_is_document_answers_as_the_folders_rule_for_html_and_markdown(tmp_path, capsys):
    """The eli check calls `annotate is-document` to know which pages are
    documents: a Markdown file counts when its HTML twin would."""
    from annotate import folders
    reports = tmp_path / "reports"
    elsewhere = tmp_path / "elsewhere"
    reports.mkdir()
    elsewhere.mkdir()
    folders.add(str(reports))
    for name in ("weekly.html", "weekly.md"):
        assert cli.main(["is-document", str(reports / name)]) == 0, name
        assert capsys.readouterr().out == "document\n"
        assert cli.main(["is-document", str(elsewhere / name)]) == 1, name
        assert capsys.readouterr().out == "not a document\n"


def _hook_context(path, capsys):
    assert cli.main(["register", str(path), "--session", "s1", "--hook"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    return answer["hookSpecificOutput"]["additionalContext"]


def test_the_main_session_is_told_to_wait_in_the_very_words_of_before(daemon, make_doc,
                                                                       capsys):
    """The witness of the subagent variant: the main session's text is the
    0.9.4 one, to the character."""
    path = make_doc("<p>x</p>")
    context = _hook_context(path, capsys)
    doc_id = registry.register(path)["id"]
    url = f"http://127.0.0.1:{config.load_config().port}/docs/{doc_id}"
    command = f"{config.annotate_command()} wait {doc_id}"
    assert context == (
        f"annotate: {path} is registered as document {doc_id}; the user reads and "
        f"annotates it at {url} . So that the user's notes come back to THIS "
        f"conversation, start this command once, as a background command "
        f"(run_in_background), and do not wait for it: `{command}`. It ends when the "
        f"user sends notes, and its output is the notes. Skip it if it is already "
        f"running for {doc_id}.")


def test_a_subagent_is_told_not_to_wait_but_to_report_the_command(daemon, make_doc,
                                                                   capsys, monkeypatch):
    """A background `annotate wait` dies with the subagent that started it:
    the notes would reach no one, and the document would look listened to."""
    monkeypatch.setenv(cli.SUBAGENT_VARIABLE, "agent-7f3a")
    path = make_doc("<p>x</p>")
    context = _hook_context(path, capsys)
    doc_id = registry.register(path)["id"]
    url = f"http://127.0.0.1:{config.load_config().port}/docs/{doc_id}"
    command = f"{config.annotate_command()} wait {doc_id}"
    assert f"{path} is registered as document {doc_id}" in context
    assert "You are a subagent: do NOT start `annotate wait` yourself" in context
    assert "would end with you" in context and "notes would be lost" in context
    assert "copy into your final report, word for word" in context
    assert f"the address {url} and the command `{command}`" in context
    assert "the session that launched you starts that command once" in context
    assert "start this command once, as a background command" not in context
    assert "run_in_background" not in context


@pytest.mark.parametrize("subagent", ["", "agent-7f3a"])
def test_nothing_is_said_while_a_session_listens_even_to_a_subagent(
        daemon, make_doc, capsys, monkeypatch, subagent):
    if subagent:
        monkeypatch.setenv(cli.SUBAGENT_VARIABLE, subagent)
    path = make_doc("<p>x</p>")
    doc_id = registry.register(path, session="s1")["id"]
    waiter = threading.Thread(target=lambda: daemon.sender.board.wait(
        doc_id, "s1", "/", lambda: True, 10), daemon=True)
    waiter.start()
    assert _listening(doc_id)
    assert cli.main(["register", str(path), "--hook"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
    daemon.sender.board.deliver(doc_id, "release")
    waiter.join(5)
