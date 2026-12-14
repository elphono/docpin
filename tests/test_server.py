from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

import pytest

import annotate
from annotate import browser, claude, listeners, registry, sender, server, sync, terminal
from annotate.config import Config
from fakes import RecordingOpener, compact, conversation, register_session, transcript


class Daemon:
    def __init__(self, srv: server.AnnotateServer) -> None:
        self.srv = srv
        self.port = srv.port

    def request(self, method, path, body=None, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": f"localhost:{self.port}"}
        if method in ("PUT", "POST", "DELETE"):
            hdrs["X-Annotate"] = "test"
        hdrs.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        if raw:
            return resp.status, payload
        try:
            return resp.status, json.loads(payload or b"null")
        except json.JSONDecodeError:
            return resp.status, payload.decode("utf-8", "replace")


@pytest.fixture
def daemon():
    opener = RecordingOpener()
    cfg = Config()
    srv = server.make_server(cfg, port=0, send=sender.Sender(cfg, opener=opener))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    d = Daemon(srv)
    d.opener = opener  # type: ignore[attr-defined]
    yield d
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def doc_with_files(make_doc):
    path = make_doc("<h1>T</h1><p>Hello</p><img src='figures/f.png'>")
    figures = path.parent / "figures"
    figures.mkdir()
    (figures / "f.png").write_bytes(b"\x89PNG fake")
    (path.parent.parent / "secret.txt").write_text("outside the docs folder")
    return path


def test_document_is_served_from_disk_with_the_overlay(daemon, make_doc):
    path = make_doc("<p>version one</p>")
    doc_id = registry.register(path)["id"]
    status, page = daemon.request("GET", f"/docs/{doc_id}")
    assert status == 200
    assert 'src="/static/annotate.js"' in page and "version one" in page
    path.write_text(path.read_text().replace("version one", "version two"))
    assert "version two" in daemon.request("GET", f"/docs/{doc_id}")[1]


def test_relative_files_are_served_and_nothing_outside_the_folder(daemon, doc_with_files):
    doc_id = registry.register(doc_with_files)["id"]
    status, body = daemon.request("GET", f"/docs/{doc_id}/files/figures/f.png", raw=True)
    assert (status, body) == (200, b"\x89PNG fake")
    outside = doc_with_files.parent.parent / "secret.txt"
    (doc_with_files.parent / "link.txt").symlink_to(outside)
    for attempt in ("../secret.txt", "%2e%2e/secret.txt", "..%2fsecret.txt",
                    "figures/../../secret.txt", "%2Fetc%2Fpasswd", "link.txt"):
        status, body = daemon.request("GET", f"/docs/{doc_id}/files/{attempt}", raw=True)
        assert status == 403, (attempt, status)
        assert b"outside the docs folder" not in body


def test_contained_file_refuses_every_escape(tmp_path):
    folder = tmp_path / "docs"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "ok.txt").write_text("ok")
    (tmp_path / "secret").write_text("no")
    assert server.contained_file(folder, "sub/ok.txt").read_text() == "ok"
    for bad in ("../secret", "sub/../../secret", str(tmp_path / "secret"), "a\x00b"):
        with pytest.raises(server.Refused):
            server.contained_file(folder, bad)


def test_annotations_round_trip_and_status(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"))["id"]
    items = [{"id": "n1", "selector": "body > p:nth-of-type(1)", "quote": "Hello",
              "note": "louder", "offset_x": 5, "offset_y": 6}]
    status, body = daemon.request("PUT", f"/api/docs/{doc_id}/annotations", items)
    assert status == 200 and body["annotations"][0]["note"] == "louder"
    assert daemon.request("GET", f"/api/docs/{doc_id}/annotations")[1]["annotations"][0]["id"] == "n1"
    status, listing = daemon.request("GET", "/api/docs")
    entry = listing["docs"][0]
    assert (entry["status"], entry["annotations"], entry["pending"]) == ("annotated", 1, 1)
    assert daemon.request("PUT", f"/api/docs/{doc_id}/annotations", {"x": 1})[0] == 400


def test_send_without_a_listener_opens_a_tab(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="s0")["id"]
    assert daemon.request("POST", f"/api/docs/{doc_id}/send")[0] == 409   # nothing yet
    daemon.request("PUT", f"/api/docs/{doc_id}/annotations",
                   [{"id": "n1", "selector": "body", "quote": "", "note": "x"}])
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/send")
    assert status == 200 and body["count"] == 1 and body["target"] == "terminal"
    assert registry.get(doc_id)["status"] == "delivered"
    assert len(daemon.opener.calls) == 1


def test_resend_through_the_daemon_sends_the_last_batch_again(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="s0")["id"]
    assert daemon.request("POST", f"/api/docs/{doc_id}/resend")[0] == 409  # nothing sent
    daemon.request("PUT", f"/api/docs/{doc_id}/annotations",
                   [{"id": "n1", "selector": "body", "quote": "", "note": "x"}])
    daemon.request("POST", f"/api/docs/{doc_id}/send")
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/resend")
    assert status == 200 and body["count"] == 1 and "1 note(s)" in body["message"]
    assert len(daemon.opener.calls) == 2
    assert "x" in daemon.opener.calls[1]["prompt"]


def _hold(daemon, doc_id, body=None):
    """A real `wait` request on its own connection: (thread, box)."""
    box: dict[str, object] = {}

    def run():
        box["answer"] = daemon.request("POST", f"/api/docs/{doc_id}/wait",
                                       body or {"session": "abc-123", "cwd": "/tmp"})

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    for _ in range(200):
        if daemon.request("GET", f"/api/docs/{doc_id}")[1].get("listening"):
            break
        threading.Event().wait(0.01)
    return thread, box


def test_a_held_wait_receives_the_notes_and_no_tab_opens(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="abc-123")["id"]
    assert daemon.request("GET", f"/api/docs/{doc_id}")[1]["listening"] is False
    thread, box = _hold(daemon, doc_id)
    assert daemon.request("GET", "/api/docs")[1]["docs"][0]["listening"] is True
    daemon.request("PUT", f"/api/docs/{doc_id}/annotations",
                   [{"id": "n1", "selector": "body", "quote": "", "note": "make it red"}])
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/send")
    thread.join(10)
    assert (status, body["target"], body["session"]) == (200, "session", "abc-123")
    answer_status, answer = box["answer"]  # type: ignore[misc]
    assert answer_status == 200 and "make it red" in answer["prompt"]
    assert daemon.opener.calls == []
    assert registry.get(doc_id)["cwd"] == "/tmp"


def test_a_listening_answer_for_a_session_counts_only_the_waiters_that_may_take_its_notes(
        daemon, make_doc):
    """`?session=` answers for that session only, as the hook asks it. The plain
    answer, and `protected` (what a batch respects), still count a waiter of any
    session."""
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="session-a")["id"]
    thread, box = _hold(daemon, doc_id, {"session": "session-a", "cwd": "/tmp"})
    assert daemon.request("GET", f"/api/docs/{doc_id}")[1]["listening"] is True
    own = daemon.request("GET", f"/api/docs/{doc_id}?session=session-a")[1]
    assert own["listening"] is True
    other = daemon.request("GET", f"/api/docs/{doc_id}?session=session-b")[1]
    assert other["listening"] is False
    assert other["protected"] == "a session listens for its notes"
    daemon.srv.sender.board.deliver(doc_id, "release", "session-a")
    thread.join(10)
    answer_status, answer = box["answer"]
    assert answer_status == 200 and answer["prompt"] == "release"


def test_a_wait_answers_nothing_when_its_hold_expires(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"))["id"]
    daemon.srv.wait_hold = 0.3
    assert daemon.request("POST", f"/api/docs/{doc_id}/wait", {}) == (200, {"prompt": None})


def test_a_wait_whose_client_left_stops_listening(daemon, make_doc, monkeypatch):
    monkeypatch.setattr(listeners, "STEP", 0.05)
    doc_id = registry.register(make_doc("<p>Hello</p>"))["id"]
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", f"/api/docs/{doc_id}/wait", body=b"{}",
                 headers={"Host": f"localhost:{daemon.port}", "X-Annotate": "t"})
    for _ in range(200):
        if daemon.request("GET", f"/api/docs/{doc_id}")[1]["listening"]:
            break
        threading.Event().wait(0.01)
    assert daemon.request("GET", f"/api/docs/{doc_id}")[1]["listening"] is True
    conn.close()                      # the session ended: its background command died
    for _ in range(200):
        if not daemon.request("GET", f"/api/docs/{doc_id}")[1]["listening"]:
            break
        threading.Event().wait(0.01)
    assert daemon.request("GET", f"/api/docs/{doc_id}")[1]["listening"] is False


def test_a_wait_on_an_unknown_document_is_a_404(daemon):
    assert daemon.request("POST", "/api/docs/nope1234/wait", {})[0] == 404


def test_a_bogus_session_or_folder_in_a_wait_is_ignored(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="s0")["id"]
    before = registry.get(doc_id)["cwd"]
    thread, _ = _hold(daemon, doc_id, {"session": "x; rm -rf /", "cwd": "relative/dir"})
    daemon.request("PUT", f"/api/docs/{doc_id}/annotations",
                   [{"id": "n1", "selector": "body", "quote": "", "note": "x"}])
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/send")
    thread.join(10)
    assert body["target"] == "session" and body["session"] == ""
    assert registry.get(doc_id)["cwd"] == before and registry.get(doc_id)["session_id"] == "s0"


def test_mutations_need_the_client_header_and_a_local_origin(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"))["id"]
    path = f"/api/docs/{doc_id}/send"
    # With the header and no Origin, the request reaches the sender (409:
    # nothing to send yet).
    assert daemon.request("POST", path)[0] == 409
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=5)
    conn.request("POST", path, headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403          # header missing
    conn.close()
    assert daemon.request("POST", path, headers={"Origin": "https://evil.example"})[0] == 403
    assert daemon.request("GET", "/api/docs", headers={"Host": "evil.example:80"})[0] == 403


def test_forget_and_delete(daemon, make_doc):
    keep = make_doc("<p>a</p>", name="a.html")
    drop = make_doc("<p>b</p>", name="b.html")
    a = registry.register(keep)["id"]
    b = registry.register(drop)["id"]
    assert daemon.request("DELETE", f"/api/docs/{a}")[0] == 200
    assert daemon.request("DELETE", f"/api/docs/{b}?delete=1")[0] == 200
    assert keep.exists() and not drop.exists()
    assert daemon.request("GET", "/api/docs")[1]["docs"] == []
    assert daemon.request("GET", f"/docs/{a}")[0] == 404


def test_open_uses_the_browser_module(daemon, make_doc, monkeypatch):
    doc_id = registry.register(make_doc("<p>a</p>"))["id"]
    opened = []
    monkeypatch.setattr(browser, "open_url", lambda url: opened.append(url) or "fake")
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/open")
    assert status == 200 and opened == [f"http://127.0.0.1:{daemon.port}/docs/{doc_id}"]


def test_static_files_and_index(daemon, make_doc):
    registry.register(make_doc("<p>a</p>", title="Indexed"))
    status, js = daemon.request("GET", "/static/annotate.js", raw=True)
    assert status == 200 and b"data-annotate-doc" in js
    assert daemon.request("GET", "/static/../server.py", raw=True)[0] in (403, 404)
    status, page = daemon.request("GET", "/")
    assert status == 200 and '<script src="/static/index.js">' in page
    status, js = daemon.request("GET", "/static/index.js", raw=True)
    assert status == 200 and b"/api/docs" in js and b"/api/folders" in js
    assert b"/api/scan" in js and b"/api/sessions" in js and b"/session'" in js


def test_a_missing_file_is_gone_not_a_crash(daemon, make_doc):
    path = make_doc("<p>a</p>")
    doc_id = registry.register(path)["id"]
    Path(path).unlink()
    assert daemon.request("GET", f"/docs/{doc_id}")[0] == 410


def test_urls_given_to_windows_use_the_ipv4_loopback(daemon):
    # Measured 2026-10-05 with networkingMode=mirrored: from Windows,
    # 127.0.0.1:8765 answers in 22 ms, localhost:8765 times out (tried as ::1).
    assert daemon.srv.base_url() == f"http://127.0.0.1:{daemon.port}"


def test_the_listing_groups_documents_by_session(daemon, make_doc):
    a = registry.register(make_doc("<p>a</p>", name="a.html"), session="s-one")["id"]
    b = registry.register(make_doc("<p>b</p>", name="b.html"), session="")["id"]
    listing = daemon.request("GET", "/api/docs")[1]
    assert [g["session_id"] for g in listing["sessions"]] == ["s-one", ""]
    assert listing["sessions"][0]["docs"] == [a] and listing["sessions"][1]["docs"] == [b]
    assert listing["sessions"][1]["title"] == "documents without a known session"


def test_the_daemon_buttons_go_through_service_control(daemon, monkeypatch):
    asked = []
    monkeypatch.setattr(server.service, "control", asked.append)
    assert daemon.request("POST", "/api/daemon/restart") == (202, {"daemon": "restart"})
    assert daemon.request("POST", "/api/daemon/stop")[0] == 202
    assert asked == ["restart", "stop"]


def test_a_daemon_button_without_the_client_header_is_refused(daemon, monkeypatch):
    asked = []
    monkeypatch.setattr(server.service, "control", asked.append)
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", "/api/daemon/stop", headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403 and asked == []


def test_a_refused_daemon_action_is_a_409_with_its_reason(daemon, monkeypatch):
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    status, body = daemon.request("POST", "/api/daemon/stop")
    assert status == 409 and "not started by systemd" in body["error"]
    assert daemon.request("POST", "/api/daemon/start")[0] == 409


def test_the_send_answer_carries_the_sentence_every_surface_shows(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"))["id"]
    daemon.request("PUT", f"/api/docs/{doc_id}/annotations",
                   [{"id": "n1", "selector": "body", "quote": "", "note": "x"}])
    body = daemon.request("POST", f"/api/docs/{doc_id}/send")[1]
    assert body["message"] == "1 note(s) opened in a terminal tab, in a NEW session."


# -- tracked folders and the rescan (2026-10-07) --------------------------------

def _settled(daemon):
    import time
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        body = daemon.request("GET", "/api/folders")[1]
        if body["scan"]["running"] is None:
            return body
        time.sleep(0.02)
    raise AssertionError("the rescan never ended")


def test_a_folder_added_from_the_page_is_tracked_and_its_recent_files_taken(daemon,
                                                                            tmp_path):
    import os
    import time
    reports = tmp_path / "reports"
    (reports / "run-1").mkdir(parents=True)
    fresh = reports / "run-1" / "fresh.html"
    fresh.write_text("<title>Fresh</title>")
    old = reports / "old.html"
    old.write_text("<title>Old</title>")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    status, body = daemon.request("POST", "/api/folders", {"path": str(reports), "days": 7})
    assert status == 201 and body["started"] is True
    listing = _settled(daemon)
    assert {"path": str(reports.resolve()), "docs_only": False, "exists": True} \
        in listing["folders"]
    assert listing["scan"]["last"]["added"] == 1
    assert [d["path"] for d in registry.all_docs().values()] == [str(fresh)]


def test_a_rescan_from_the_page_covers_every_folder(daemon, tmp_path):
    import os
    doc = tmp_path / "workspace" / "repo" / "docs" / "a.html"
    doc.parent.mkdir(parents=True)
    doc.write_text("<title>A</title>")
    old = doc.parent / "old.html"                    # listed, and older than any window
    old.write_text("<title>Old</title>")
    os.utime(old, (1000.0, 1000.0))
    old_id = registry.register(old)["id"]
    assert daemon.request("POST", "/api/scan", {"days": 1}) == \
        (202, {"started": True, "days": 1.0})
    last = _settled(daemon)["scan"]["last"]
    assert (last["added"], last["removed"], last["kept"], last["prune"]) == (1, 1, 0, True)
    assert old_id not in registry.all_docs() and old.exists()
    assert daemon.request("POST", "/api/scan")[1]["days"] == 7.0    # no body: the default
    _settled(daemon)


def test_a_rescan_from_the_page_keeps_the_document_a_session_waits_for(daemon, make_doc):
    import os
    path = make_doc("<p>w</p>")
    os.utime(path, (1000.0, 1000.0))
    doc_id = registry.register(path)["id"]
    thread, box = _hold(daemon, doc_id)
    daemon.request("POST", "/api/scan", {"days": 1})
    last = _settled(daemon)["scan"]["last"]
    assert (last["removed"], last["kept"]) == (0, 1) and doc_id in registry.all_docs()
    daemon.srv.sender.board.deliver(doc_id, "release")
    thread.join(10)


def test_a_folder_removed_from_the_page_is_no_longer_listed(daemon, tmp_path):
    ws = str((tmp_path / "workspace").resolve())
    (tmp_path / "workspace").mkdir()
    assert [f["path"] for f in daemon.request("GET", "/api/folders")[1]["folders"]] == [ws]
    status, body = daemon.request("DELETE", "/api/folders?path=" + ws)
    assert status == 200 and body["removed"]["path"] == ws
    assert daemon.request("GET", "/api/folders")[1]["folders"] == []
    assert daemon.request("DELETE", "/api/folders?path=" + ws)[0] == 400


@pytest.mark.parametrize("body", [{"path": "/usr"}, {"path": "relative"}, {},
                                  {"path": "~", "days": 0}])
def test_a_bad_folder_or_window_is_a_400_with_its_reason(daemon, body):
    status, answer = daemon.request("POST", "/api/folders", body)
    assert status == 400 and answer["error"]
    assert daemon.request("POST", "/api/scan", {"days": "x"})[0] == 400


def test_an_excluded_folder_from_the_page_unmanages_what_is_listed_under_it(daemon, make_doc):
    page = make_doc("<p>p</p>", name="index.html", folder="docs/app")
    kept = make_doc("<p>k</p>", name="kept.html", folder="docs/app")
    report = make_doc("<p>r</p>", name="report.html")
    ids = {p.name: registry.register(p)["id"] for p in (page, kept, report)}
    registry.update(ids["kept.html"], status="delivered")         # the session is on it
    app = str(page.parent.resolve())
    status, body = daemon.request("POST", "/api/folders/excluded", {"path": app})
    assert status == 201 and (body["forgotten"], body["kept"]) == (1, 1)
    assert body["message"].startswith(f"Excluded: {app}. 1 document(s) under it unmanaged")
    assert set(registry.all_docs()) == {ids["kept.html"], ids["report.html"]}
    listing = daemon.request("GET", "/api/folders")[1]
    assert listing["excluded"] == [{"path": app, "exists": True}]
    docs = {d["id"]: d for d in daemon.request("GET", "/api/docs")[1]["docs"]}
    assert docs[ids["kept.html"]]["protected"] == "the session is on it"
    assert docs[ids["report.html"]]["protected"] == ""
    status, body = daemon.request("DELETE", "/api/folders/excluded?path=" + app)
    assert status == 200 and body["removed"] == {"path": app}
    assert daemon.request("GET", "/api/folders")[1]["excluded"] == []
    assert daemon.request("DELETE", "/api/folders/excluded?path=" + app)[0] == 400
    assert daemon.request("POST", "/api/folders/excluded", {"path": "/usr"})[0] == 400
    assert daemon.request("GET", "/api/folders/excluded")[0] == 405


def test_folder_and_rescan_requests_need_the_client_header(daemon, tmp_path):
    for method, path in (("POST", "/api/folders"), ("POST", "/api/scan"),
                         ("DELETE", "/api/folders?path=/x"),
                         ("POST", "/api/folders/excluded"),
                         ("DELETE", "/api/folders/excluded?path=" + str(tmp_path))):
        conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
        conn.request(method, path, body=json.dumps({"path": str(tmp_path)}),
                     headers={"Host": f"localhost:{daemon.port}"})
        assert conn.getresponse().status == 403
        conn.close()
    assert daemon.srv.catchups.state() == {"running": None, "last": None}
    from annotate import folders
    assert folders.load_excluded() == []


# -- attaching a document to a conversation (2026-10-08) -----------------------

def _attach(daemon, doc_id, body, headers=None):
    return daemon.request("POST", f"/api/docs/{doc_id}/session", body, headers=headers)


def _groups(daemon):
    """(session, documents) per group; documents sorted, since two registered
    within the same second have no defined order."""
    return [(g["session_id"], sorted(g["docs"]))
            for g in daemon.request("GET", "/api/docs")[1]["sessions"]]


def test_attaching_a_document_writes_its_session_and_moves_it_to_that_group(daemon, make_doc,
                                                                              tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    conversation(claude.projects_dir(), "s-att", cwd=str(work), title="Attached session")
    a = registry.register(make_doc("<p>a</p>", name="a.html"), session="")["id"]
    b = registry.register(make_doc("<p>b</p>", name="b.html"), session="")["id"]
    assert _groups(daemon) == [("", sorted([a, b]))]
    status, body = _attach(daemon, a, {"session": "s-att"})
    assert status == 200 and body["doc"]["session_id"] == "s-att"
    assert body["message"].startswith("Test doc attached to Attached session")
    assert registry.get(a)["session_id"] == "s-att" and registry.get(a)["cwd"] == str(work)
    assert registry.get(b)["session_id"] == ""
    assert _groups(daemon) == [("s-att", [a]), ("", [b])]
    assert daemon.request("GET", "/api/docs")[1]["sessions"][0]["title"] == "Attached session"


def test_a_session_this_machine_cannot_resume_is_refused_with_a_400(daemon, make_doc):
    projects = claude.projects_dir()
    transcript(projects, "s-title-only", lines=(compact({"type": "ai-title", "aiTitle": "T"}),))
    conversation(projects, "agent-sub", folder="-r/s-parent/subagents")
    doc = registry.register(make_doc("<p>a</p>"), session="s-keep")["id"]
    for body in ({"session": "nope-1234"}, {"session": "s-title-only"},
                 {"session": "agent-sub"}, {"session": "../etc"}, {"session": "a b"},
                 {"session": 42}, {}, {"session": "s-keep", "cwd": 7}):
        status, answer = _attach(daemon, doc, body)
        assert status == 400 and answer["error"], (body, status, answer)
    assert "no conversation nope-1234 on this machine" in _attach(
        daemon, doc, {"session": "nope-1234"})[1]["error"]
    assert registry.get(doc)["session_id"] == "s-keep"
    assert _attach(daemon, "nope0000", {"session": ""})[0] == 404


def test_attaching_needs_the_client_header_and_a_local_origin(daemon, make_doc):
    conversation(claude.projects_dir(), "s-ok")
    doc = registry.register(make_doc("<p>a</p>"), session="")["id"]
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", f"/api/docs/{doc}/session", body=json.dumps({"session": "s-ok"}),
                 headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403
    conn.close()
    assert _attach(daemon, doc, {"session": "s-ok"},
                   headers={"Origin": "https://evil.example"})[0] == 403
    assert registry.get(doc)["session_id"] == ""
    assert _attach(daemon, doc, {"session": "s-ok"})[0] == 200     # the same, with the header
    assert registry.get(doc)["session_id"] == "s-ok"


def test_detaching_puts_the_document_back_among_those_without_a_session(daemon, make_doc):
    conversation(claude.projects_dir(), "s-one")
    doc = registry.register(make_doc("<p>a</p>"), session="s-one")["id"]
    assert _groups(daemon) == [("s-one", [doc])]
    status, body = _attach(daemon, doc, {"session": ""})
    assert status == 200 and "detached" in body["message"]
    assert registry.get(doc)["session_id"] == ""
    assert _groups(daemon) == [("", [doc])]


def test_an_attach_keeps_the_status_and_never_a_deleted_worktree_folder(daemon, make_doc,
                                                                         tmp_path):
    path = make_doc("<p>a</p>")
    repo = tmp_path / "workspace" / "repo"
    conversation(claude.projects_dir(), "s-wt",
                 cwd=str(repo / ".claude" / "worktrees" / "agent-x"))   # gone since
    doc = registry.register(path, session="s0")["id"]
    registry.update(doc, status="delivered")
    assert _attach(daemon, doc, {"session": "s-wt"})[0] == 200
    assert registry.get(doc)["cwd"] == str(repo)
    assert registry.get(doc)["status"] == "delivered", "an attach is not the session's answer"
    assert _attach(daemon, doc, {"session": "s-wt", "cwd": str(tmp_path)})[0] == 200
    assert registry.get(doc)["cwd"] == str(tmp_path)
    assert _attach(daemon, doc, {"session": "s-wt", "cwd": "relative/dir"})[0] == 400
    assert registry.get(doc)["cwd"] == str(tmp_path)


def test_the_session_list_is_read_without_the_client_header(daemon, tmp_path):
    conversation(claude.projects_dir(), "s-a", cwd="/work", title="A", when=1000.0)
    conversation(claude.projects_dir(), "s-b", cwd="/other", when=2000.0)
    inbox_socket = tmp_path / "s.sock"
    inbox_socket.write_text("")
    register_session("s-a", inbox_socket)
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("GET", "/api/sessions", headers={"Host": f"localhost:{daemon.port}"})
    response = conn.getresponse()
    body = json.loads(response.read())
    conn.close()
    assert response.status == 200 and body["limit"] == claude.SESSION_LIMIT
    assert body["sessions"] == [
        {"id": "s-a", "title": "A", "cwd": "/work", "last_active": 1000.0, "open": True},
        {"id": "s-b", "title": "", "cwd": "/other", "last_active": 2000.0, "open": False}]
    assert daemon.request("POST", "/api/sessions", {})[0] == 405


def test_the_listing_says_which_session_groups_are_open(daemon, make_doc, tmp_path):
    registry.register(make_doc("<p>a</p>", name="a.html"), session="s-open")
    registry.register(make_doc("<p>b</p>", name="b.html"), session="s-closed")
    registry.register(make_doc("<p>c</p>", name="c.html"), session="")
    inbox_socket = tmp_path / "s.sock"
    inbox_socket.write_text("")
    register_session("s-open", inbox_socket)
    groups = daemon.request("GET", "/api/docs")[1]["sessions"]
    assert {g["session_id"]: g["open"] for g in groups} == {
        "s-open": True, "s-closed": False, "": False}


def test_each_session_group_says_when_its_conversation_was_last_written(daemon, make_doc):
    conversation(claude.projects_dir(), "s-used", cwd="/work", when=1234.5)
    registry.register(make_doc("<p>a</p>", name="a.html"), session="s-used")
    registry.register(make_doc("<p>b</p>", name="b.html"), session="s-no-transcript")
    registry.register(make_doc("<p>c</p>", name="c.html"), session="")
    groups = daemon.request("GET", "/api/docs")[1]["sessions"]
    assert {g["session_id"]: g["last_active"] for g in groups} == {
        "s-used": 1234.5, "s-no-transcript": None, "": None}


def test_the_folder_field_is_offered_subfolders(daemon, tmp_path):
    (tmp_path / "pick" / "alpha").mkdir(parents=True)
    from urllib.parse import quote
    body = daemon.request("GET", "/api/folders/suggest?path=" + quote(str(tmp_path / "pick") + "/"))[1]
    assert body["folders"] == [str((tmp_path / "pick" / "alpha").resolve())]


def test_a_daemon_says_when_its_code_changed_on_disk_since_it_started(daemon, tmp_path):
    # Measured 2026-10-09: the page (read from disk at every request) grouped
    # by repository while the daemon, started the day before, still ran the
    # Python that sent no repository, and the page drew wrong groups silently.
    assert daemon.request("GET", "/api/docs")[1]["stale"] is False   # the real code, untouched
    assert daemon.request("GET", "/api/docs")[1]["version"] == annotate.__version__
    code = tmp_path / "code"
    code.mkdir()
    (code / "registry.py").write_text("x = 1\n")
    daemon.srv.code_dir = code
    daemon.srv.code_at_start = server.code_fingerprint(code)
    assert daemon.request("GET", "/api/docs")[1]["stale"] is False
    (code / "registry.py").write_text("x = 22\n")                      # an update lands
    assert daemon.request("GET", "/api/docs")[1]["stale"] is True
    (code / "registry.py").write_text("x = 1\n")
    (code / "new_module.py").write_text("")                            # a module added
    assert daemon.request("GET", "/api/docs")[1]["stale"] is True


def test_the_baseline_route_gives_both_versions_and_nothing_before_a_send(daemon, make_doc):
    path = make_doc("<p>as sent</p>")
    doc_id = registry.register(path, session="sess-1")["id"]
    status, body = daemon.request("GET", f"/api/docs/{doc_id}/baseline")
    assert status == 404 and "nothing was sent" in body["error"]
    sent = path.read_text()
    registry.take_baseline(doc_id, "T1")
    path.write_text(sent.replace("as sent", "corrected"))
    status, body = daemon.request("GET", f"/api/docs/{doc_id}/baseline")
    assert status == 200
    assert (body["reference"], body["at"]) == (sent, "T1")
    assert "corrected" in body["current"] and "annotate.js" not in body["current"]
    path.unlink()
    assert daemon.request("GET", f"/api/docs/{doc_id}/baseline")[0] == 410


def test_mark_as_read_needs_the_client_header_and_moves_the_reference(daemon, make_doc):
    path = make_doc("<p>first</p>")
    doc_id = registry.register(path)["id"]
    registry.take_baseline(doc_id, "T1")
    path.write_text(path.read_text().replace("first", "second"))
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=5)
    conn.request("POST", f"/api/docs/{doc_id}/baseline",
                 headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403          # header missing
    conn.close()
    assert "first" in (registry.read_baseline(doc_id) or "")
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/baseline")
    assert status == 200 and body["at"] and registry.get(doc_id)["baseline_at"] == body["at"]
    assert "second" in (registry.read_baseline(doc_id) or "")


# -- Cleanup files (2026-10-19) ---------------------------------------------------

def test_cleanup_files_from_the_page_unmanages_what_it_showed_and_deletes_nothing(daemon,
                                                                                   make_doc):
    from annotate import cleanup
    shown = make_doc("<p>s</p>", name="shown.html")
    later = make_doc("<p>l</p>", name="later.html")            # appeared after the click
    kept = make_doc("<p>k</p>", name="kept.html")
    owned = make_doc("<p>o</p>", name="owned.html")
    ids = {p.name: registry.register(p, session="s-1" if p is owned else "")["id"]
           for p in (shown, later, kept, owned)}
    registry.update(ids["kept.html"], status="delivered")
    listing = daemon.request("GET", "/api/docs")[1]
    assert listing["cleanup_after_days"] == cleanup.CLEANUP_AFTER_DAYS
    status, body = daemon.request("POST", "/api/cleanup",
                                  {"ids": [ids["shown.html"], ids["kept.html"]]})
    assert status == 200 and (body["forgotten"], body["kept"]) == (1, 1)
    assert body["after_days"] == 30.0 and "their files are deleted on" in body["message"]
    assert set(registry.all_docs()) == {ids["later.html"], ids["kept.html"], ids["owned.html"]}
    assert all(p.exists() for p in (shown, later, kept, owned))
    assert set(registry.cleanup_index()) == {str(shown)}
    assert daemon.request("POST", "/api/cleanup", {"ids": "all"})[0] == 400
    status, body = daemon.request("POST", "/api/cleanup", {})       # no ids: the whole group
    assert status == 200 and body["forgotten"] == 1
    assert set(registry.all_docs()) == {ids["kept.html"], ids["owned.html"]}


def test_cleanup_files_of_a_session_never_touches_another_session(daemon, make_doc):
    """Since 2026-10-20 every session group has its button: the batch takes
    the documents of THAT session only, whatever ids the page sends."""
    docs = {name: make_doc(f"<p>{name}</p>", name=f"{name}.html")
            for name in ("mine", "mine-delivered", "theirs", "nobody")}
    sessions = {"mine": "s-1", "mine-delivered": "s-1", "theirs": "s-2", "nobody": ""}
    ids = {name: registry.register(path, session=sessions[name])["id"]
           for name, path in docs.items()}
    registry.update(ids["mine-delivered"], status="delivered")
    status, body = daemon.request("POST", "/api/cleanup",
                                  {"session": "s-1", "ids": list(ids.values())})
    assert status == 200 and (body["forgotten"], body["kept"]) == (1, 1)
    assert body["message"].startswith("1 document(s) of the session s-1 unmanaged")
    assert set(registry.all_docs()) == {ids["mine-delivered"], ids["theirs"], ids["nobody"]}
    assert set(registry.cleanup_index()) == {str(docs["mine"])}
    assert daemon.request("POST", "/api/cleanup", {"session": 42})[0] == 400
    assert daemon.request("POST", "/api/cleanup", {"session": "s-3"})[1]["forgotten"] == 0
    assert len(registry.all_docs()) == 3


def test_cleanup_files_needs_the_client_header_and_a_local_origin(daemon, make_doc):
    doc = registry.register(make_doc("<p>a</p>"), session="")["id"]
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", "/api/cleanup", body=b"{}",
                 headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403
    conn.close()
    assert daemon.request("POST", "/api/cleanup", {},
                          headers={"Origin": "https://evil.example"})[0] == 403
    assert list(registry.all_docs()) == [doc] and registry.cleanup_index() == {}
    assert daemon.request("GET", "/api/cleanup")[0] == 404


def test_cleanup_files_from_the_page_keeps_the_document_a_session_waits_for(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>w</p>"), session="")["id"]
    thread, box = _hold(daemon, doc_id, {"session": "", "cwd": "/tmp"})
    assert daemon.request("GET", "/api/docs")[1]["docs"][0]["protected"] == \
        "a session listens for its notes"
    body = daemon.request("POST", "/api/cleanup", {})[1]
    assert (body["forgotten"], body["kept"]) == (0, 1) and doc_id in registry.all_docs()
    daemon.srv.sender.board.deliver(doc_id, "release")
    thread.join(10)


# -- resume a session from its id chip (2026-11-18) ----------------------------

def _resume(daemon, session, **kwargs):
    return daemon.request("POST", f"/api/sessions/{session}/resume", **kwargs)


def test_resuming_a_session_opens_one_tab_without_a_prompt_in_its_latest_document_folder(
        daemon, make_doc, tmp_path):
    """The folder is the one of the most recent listed document, not the
    transcript's: a conversation received from the other machine names a
    folder of that machine there."""
    older, newer = tmp_path / "older", tmp_path / "newer"
    older.mkdir()
    newer.mkdir()
    conversation(claude.projects_dir(), "s-res", cwd="/the/other/machine", title="Resumed one")
    first = registry.register(make_doc("<p>a</p>", name="a.html"), session="s-res", cwd=older)
    second = registry.register(make_doc("<p>b</p>", name="b.html"), session="s-res", cwd=newer)
    registry.update(first["id"], registered_at="2026-01-01T00:00:00+00:00")
    registry.update(second["id"], registered_at="2026-01-02T00:00:00+00:00")
    status, body = _resume(daemon, "s-res")
    assert status == 200, body
    assert (body["session"], body["cwd"]) == ("s-res", str(newer.resolve()))
    assert body["message"] == f"Resumed one resumed in a terminal tab, in {newer.resolve()}."
    assert daemon.opener.calls == [{"doc_id": "resume-s-res", "cwd": str(newer.resolve()),
                                    "claude_bin": daemon.srv.cfg.claude_bin,
                                    "resume": "s-res", "prompt": ""}]
    assert registry.get(first["id"])["status"] == "new", "a resume changes no document"


def test_a_resume_falls_back_like_send_when_the_document_folder_is_gone(daemon, make_doc,
                                                                         tmp_path):
    gone = tmp_path / "gone"
    gone.mkdir()
    conversation(claude.projects_dir(), "s-gone")
    path = make_doc("<p>a</p>")
    registry.register(path, session="s-gone", cwd=gone)
    gone.rmdir()
    status, body = _resume(daemon, "s-gone")
    want = str(registry.usable_cwd(str(gone.resolve()), path))
    assert status == 200 and body["cwd"] == want and want != str(gone.resolve())
    assert [c["cwd"] for c in daemon.opener.calls] == [want]


def test_an_open_session_is_never_resumed_in_a_second_tab(daemon, make_doc, tmp_path):
    conversation(claude.projects_dir(), "s-open")
    registry.register(make_doc("<p>a</p>"), session="s-open")
    (tmp_path / "s.sock").write_text("")
    register_session("s-open", tmp_path / "s.sock")
    status, body = _resume(daemon, "s-open")
    assert status == 409 and "already open" in body["error"]
    assert daemon.opener.calls == []


def test_a_session_this_machine_cannot_resume_gets_no_tab(daemon, make_doc):
    projects = claude.projects_dir()
    transcript(projects, "s-title-only", lines=(compact({"type": "ai-title", "aiTitle": "T"}),))
    registry.register(make_doc("<p>a</p>", name="a.html"), session="s-title-only")
    registry.register(make_doc("<p>b</p>", name="b.html"), session="s-nowhere")
    for session in ("s-title-only", "s-nowhere"):
        status, body = _resume(daemon, session)
        assert status == 409 and "would not find it" in body["error"], (session, body)
    assert daemon.opener.calls == []


def test_a_session_no_listed_document_carries_or_a_bad_id_gets_no_tab(daemon, make_doc):
    conversation(claude.projects_dir(), "s-unlisted")
    registry.register(make_doc("<p>a</p>"), session="s-listed")
    status, body = _resume(daemon, "s-unlisted")
    assert status == 404 and "no listed document" in body["error"]
    for bad in ("a%20b", "..%2Fetc", "-rf", "x" * 65):
        status, body = _resume(daemon, bad)
        assert status == 400 and "is not a session id" in body["error"], (bad, body)
    assert daemon.request("GET", "/api/sessions/s-listed/resume")[0] == 405
    assert daemon.opener.calls == []


def test_resuming_needs_the_client_header_and_a_local_origin(daemon, make_doc):
    conversation(claude.projects_dir(), "s-hdr")
    registry.register(make_doc("<p>a</p>"), session="s-hdr")
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", "/api/sessions/s-hdr/resume", headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403
    conn.close()
    assert _resume(daemon, "s-hdr", headers={"Origin": "https://evil.example"})[0] == 403
    assert daemon.opener.calls == []
    assert _resume(daemon, "s-hdr")[0] == 200                   # the same, with the header
    assert len(daemon.opener.calls) == 1


def test_a_tab_that_cannot_open_is_an_http_error_with_its_reason(daemon, make_doc):
    conversation(claude.projects_dir(), "s-fail")
    registry.register(make_doc("<p>a</p>"), session="s-fail")
    daemon.opener.fail = terminal.TerminalError("wt.exe exited 1: no window")
    status, body = _resume(daemon, "s-fail")
    assert status == 500 and "wt.exe exited 1: no window" in body["error"]
    assert len(daemon.opener.calls) == 1
    # The daemon still answers on a fresh connection.
    assert daemon.request("GET", "/api/docs")[0] == 200


ARRIVAL = "5e1f0c2a-7d3b-4c61-9a8e-2b4d6f8a0c1e"


def ready_arrival(clone: Path) -> None:
    """A conversation received from the other machine and placed in `clone`,
    as `sync.poll_once` leaves it: its transcript where `claude --resume`
    looks, and its entry in the sync state."""
    clone.mkdir(parents=True)
    conversation(claude.projects_dir(), ARRIVAL, cwd=str(clone))
    sync.update({"machine_name": "mini-pc"})
    state = sync.load_state()
    state["arrivals"] = [{"session_id": ARRIVAL, "title": "Moved", "from": "laptop",
                          "sent_at": "2026-11-18T10:00:00Z", "sent_cwd": "/elsewhere/proj",
                          "sent_warnings": [], "status": "ready", "cwd": str(clone),
                          "error": "", "warnings": []}]
    sync._save_state(state)


def test_resuming_an_arrival_opens_its_tab_through_the_daemons_opener(daemon, tmp_path):
    clone = tmp_path / "here" / "proj"
    ready_arrival(clone)
    status, body = daemon.request("POST", f"/api/sync/arrivals/{ARRIVAL}/resume")
    assert status == 200, body
    assert body["message"] == f"Moved resumed in a terminal tab, in {clone}."
    [call] = daemon.opener.calls
    assert call == {
        "doc_id": f"sync-{ARRIVAL[:8]}", "cwd": str(clone), "claude_bin": Config().claude_bin,
        "resume": ARRIVAL,
        "prompt": "This conversation was moved from the machine laptop to this one (mini-pc). "
                  f"The project is now at {clone}, it was at /elsewhere/proj: paths named "
                  "earlier in the conversation may differ here.\n"
                  "Check `git status`, then wait for my next message."}


def test_an_arrival_whose_tab_cannot_open_is_an_http_error_with_its_reason(daemon, tmp_path):
    ready_arrival(tmp_path / "here" / "proj")
    daemon.opener.fail = terminal.TerminalError("neither wt.exe nor cmd.exe is on the PATH")
    status, body = daemon.request("POST", f"/api/sync/arrivals/{ARRIVAL}/resume")
    assert status == 500 and "neither wt.exe nor cmd.exe" in body["error"]
    assert len(daemon.opener.calls) == 1
    # The daemon still answers on a fresh connection.
    assert daemon.request("GET", "/api/docs")[0] == 200


def test_a_page_message_through_the_daemon_reaches_the_held_wait(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="abc-123")["id"]
    thread, box = _hold(daemon, doc_id)
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/message",
                                  {"text": "done task-3"})
    thread.join(10)
    assert (status, body["target"], body["session"]) == (200, "session", "abc-123")
    assert body["message"] == "The message delivered to the open session abc-123: it answers there."
    answer_status, answer = box["answer"]  # type: ignore[misc]
    assert answer_status == 200 and "\ndone task-3\n" in answer["prompt"]
    assert daemon.opener.calls == [] and registry.list_annotations(doc_id) == []


def test_a_page_message_needs_the_client_header_a_local_origin_and_a_real_text(
        daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="s0")["id"]
    path = f"/api/docs/{doc_id}/message"
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=5)
    conn.request("POST", path, body=b'{"text": "done"}',
                 headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403              # header missing
    conn.close()
    assert daemon.request("POST", path, {"text": "done"},
                          headers={"Origin": "https://evil.example"})[0] == 403
    for body, reason in (({"text": ""}, "empty"), ({"text": " "}, "empty"),
                         ({"text": "x" * (sender.MESSAGE_MAX + 1)}, "more than"),
                         ({}, "must be a string"), (["done"], "must be a string")):
        status, answer = daemon.request("POST", path, body)
        assert status == 400 and reason in answer["error"], (body, status, answer)
    assert daemon.opener.calls == []
    assert daemon.request("POST", "/api/docs/nope1234/message", {"text": "done"})[0] == 404


def test_a_page_message_no_session_can_take_is_an_error_with_its_reason(daemon, make_doc):
    doc_id = registry.register(make_doc("<p>Hello</p>"), session="s0")["id"]
    entry = registry.get(doc_id)
    daemon.opener.fail = terminal.TerminalError("no terminal here")
    status, body = daemon.request("POST", f"/api/docs/{doc_id}/message", {"text": "done"})
    assert status == 500 and "no terminal could be opened: no terminal here" in body["error"]
    assert registry.get(doc_id) == entry                 # nothing noted as delivered


# -- Cleanup session and Rename (2026-12-14) ----------------------------------------

def _rename(daemon, session, body):
    return daemon.request("POST", f"/api/sessions/{session}/rename", body)


def test_the_rename_route_sets_the_title_the_listing_shows(daemon, make_doc):
    conversation(claude.projects_dir(), "s-rn", cwd="/work/repo", title="Generated title")
    registry.register(make_doc("<p>a</p>"), session="s-rn")
    status, body = _rename(daemon, "s-rn", {"title": "Révision du plan"})
    assert status == 200, body
    assert body == {"title": "Révision du plan",
                    "message": "Session s-rn renamed: Révision du plan"}
    groups = daemon.request("GET", "/api/docs")[1]["sessions"]
    assert [g["title"] for g in groups] == ["Révision du plan"]


def test_a_rename_the_daemon_refuses_says_why_and_changes_no_byte(daemon, make_doc, tmp_path):
    path = conversation(claude.projects_dir(), "s-rf")
    registry.register(make_doc("<p>a</p>"), session="s-rf")
    before = path.read_bytes()
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", "/api/sessions/s-rf/rename", body=json.dumps({"title": "T"}),
                 headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403          # no X-Annotate header
    conn.close()
    assert _rename(daemon, "s-rf", ["T"])[0] == 400  # a body that is not an object
    assert _rename(daemon, "s-rf", {"nothing": 1})[0] == 400
    assert _rename(daemon, "s-rf", {"title": "  "})[0] == 400
    assert _rename(daemon, "s-rf", {"title": "x" * 201})[0] == 400
    assert _rename(daemon, "s-rf", {"title": "two\nlines"})[0] == 400
    assert _rename(daemon, "a%20b", {"title": "T"})[0] == 400
    assert daemon.request("GET", "/api/sessions/s-rf/rename")[0] == 405
    assert _rename(daemon, "s-nowhere", {"title": "T"})[0] == 404
    (tmp_path / "rf.sock").write_text("")
    register_session("s-rf", tmp_path / "rf.sock")
    status, body = _rename(daemon, "s-rf", {"title": "Titre"})
    assert status == 409 and "open" in body["error"], body
    assert path.read_bytes() == before


def test_the_cleanup_route_deletes_a_closed_session_and_answers_its_counts(daemon, make_doc):
    doc = make_doc("<p>a</p>", name="gone.html")
    registry.register(doc, session="s-cl")
    path = conversation(claude.projects_dir(), "s-cl")
    (claude.claude_dir() / "file-history" / "s-cl").mkdir(parents=True)
    status, body = daemon.request("POST", "/api/sessions/s-cl/cleanup")
    assert status == 200, body
    assert body == {"deleted": 1, "missing": 0, "history": 2,
                    "message": "Session s-cl cleaned up: 1 file(s) deleted; its conversation "
                               "is removed: claude --resume no longer lists it."}
    assert not doc.exists() and not path.exists()
    assert daemon.request("GET", "/api/docs")[1]["sessions"] == []
    status, body = daemon.request("POST", "/api/sessions/s-cl/cleanup")
    assert status == 404 and "no document and no conversation" in body["error"], body


def test_the_cleanup_route_refuses_an_open_session_and_touches_nothing(
        daemon, make_doc, tmp_path):
    doc = make_doc("<p>a</p>", name="kept.html")
    registry.register(doc, session="s-kp")
    path = conversation(claude.projects_dir(), "s-kp")
    conn = http.client.HTTPConnection("127.0.0.1", daemon.port, timeout=10)
    conn.request("POST", "/api/sessions/s-kp/cleanup",
                 headers={"Host": f"localhost:{daemon.port}"})
    assert conn.getresponse().status == 403          # no X-Annotate header
    conn.close()
    assert daemon.request("GET", "/api/sessions/s-kp/cleanup")[0] == 405
    assert daemon.request("POST", "/api/sessions/a%20b/cleanup")[0] == 400
    (tmp_path / "kp.sock").write_text("")
    register_session("s-kp", tmp_path / "kp.sock")
    status, body = daemon.request("POST", "/api/sessions/s-kp/cleanup")
    assert status == 409 and "open" in body["error"], body
    assert doc.exists() and path.exists()
    assert [d["path"] for d in registry.summary()] == [str(doc)]


def test_the_listing_says_whether_each_session_can_be_resumed(daemon, make_doc):
    conversation(claude.projects_dir(), "s-yes")
    registry.register(make_doc("<p>a</p>", name="yes.html"), session="s-yes")
    transcript(claude.projects_dir(), "s-no",
               lines=(compact({"type": "ai-title", "aiTitle": "T"}),))
    registry.register(make_doc("<p>b</p>", name="no.html"), session="s-no")
    registry.register(make_doc("<p>c</p>", name="loose.html"))
    groups = daemon.request("GET", "/api/docs")[1]["sessions"]
    assert {g["session_id"]: g["resumable"] for g in groups} == {
        "s-yes": True, "s-no": False, "": False}
