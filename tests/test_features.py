"""Features, part 1: ask+point, memory, Apple apps, jobs, routines, remembered approvals."""
from __future__ import annotations

import datetime as dt
import time

import pytest

from spacedive import broker
from spacedive.modes import explain
from spacedive.routes import apple


@pytest.fixture(autouse=True)
def data_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTODO_MEMORY_DIR", str(tmp_path / "mem"))
    monkeypatch.setenv("AUTODO_ROUTINES", str(tmp_path / "routines.json"))
    monkeypatch.setenv("AUTODO_ALWAYS", str(tmp_path / "approvals.json"))
    monkeypatch.setenv("AUTODO_NOTIFY", "0")
    broker.use(broker.Broker(broker.AutoApprover(True), policy="risky"))
    yield


# ---------- memory ----------





# ---------- ask + point ----------

SCREEN = {"app": "Mail", "title": "Inbox", "actions": [
    {"id": "e1", "kind": "click", "role": "button", "label": "Archive", "rect": {"x": 100, "y": 50, "w": 40, "h": 20}},
    {"id": "e2", "kind": "click", "role": "button", "label": "Reply", "rect": {"x": 200, "y": 50, "w": 40, "h": 20}},
    {"id": "e3", "kind": "click", "role": "button", "label": "no rect"},
]}


def test_ask_answers_and_points_at_each_step():
    pointed = []

    def model(q, app, title, els, shot):
        assert app == "Mail" and [e["id"] for e in els] == ["e1", "e2"]  # controls without a position are left out
        return {"answer": "Erst Antworten, dann Archivieren.", "steps": [{"id": "e2", "say": "Hier antworten"}, {"id": "e1", "say": "Dann archivieren"}, {"id": "zz"}]}

    said = explain.handle("Wie beantworte ich die Mail?", observe=lambda: SCREEN, screenshot=lambda: "", model=model,
                          point=lambda x, y, label: pointed.append((x, y, label)))
    explain.walk  # noqa: B018
    assert said == "Erst Antworten, dann Archivieren."
    assert pointed == [(220, 60, "Hier antworten"), (120, 60, "Dann archivieren")]  # unknown id skipped


def test_ask_without_permission_still_answers():
    def no_shot():
        raise PermissionError

    said = explain.handle("Was ist das?", observe=lambda: SCREEN, screenshot=no_shot,
                          model=lambda *a: {"answer": "Dein Posteingang.", "steps": []}, point=lambda *a: None)
    assert said == "Dein Posteingang."


def test_blank_screenshot_is_not_sent():
    sent = {}

    class C:
        def post(self, url, headers, json):
            sent.update(json)

            class R:
                def raise_for_status(self): ...
                def json(self): return {"choices": [{"message": {"content": '{"answer": "ok", "steps": []}'}}]}
            return R()

    import os
    os.environ.setdefault("OPENROUTER_API_KEY", "test")
    explain.ask_model("q", "App", "T", [], shot_b64="abc", client=C())
    assert all(part["type"] == "text" for part in sent["messages"][1]["content"])
    explain.ask_model("q", "App", "T", [], shot_b64="x" * 5000, client=C())
    assert sent["messages"][1]["content"][-1]["type"] == "image_url"


# ---------- Apple apps ----------

NOW = dt.datetime(2026, 11, 30, 10, 0)


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_reminder_with_due_date_builds_script_and_runs():
    ran = []
    said = apple.handle("Erinnere mich morgen um 9 an die Steuern",
                        chat=lambda *a, **k: {"tool": "reminder_create", "args": {"title": "Steuern", "due": "2026-12-01 09:00"}},
                        run=lambda s: ran.append(s) or "", now=NOW)
    assert said.startswith("Erledigt")
    assert 'make new reminder' in ran[0] and "set day of d to 1" in ran[0] and "set hours of d to 9" in ran[0]


def test_quotes_are_escaped_and_reads_are_free():
    script, _, writes = apple.script_for("note_create", {"title": 'Er sagte "hallo"', "body": "x"})
    assert '\\"hallo\\"' in script and writes
    said = apple.handle("Welche Termine habe ich heute?", chat=lambda *a, **k: {"tool": "events_list", "args": {"day": "2026-11-30"}},
                        run=lambda s: "Standup, Lunch mit Kevin", now=NOW)
    assert said == "2: Standup, Lunch mit Kevin"


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_unknown_tool_and_refused_write():
    assert "nicht zuordnen" in apple.handle("x", chat=lambda *a, **k: {"tool": "delete_all", "args": {}}, run=lambda s: "", now=NOW)
    broker.use(broker.Broker(broker.AutoApprover(False), policy="ask"))
    assert apple.handle("Notiz", chat=lambda *a, **k: {"tool": "note_create", "args": {"title": "t", "body": "b"}}, run=lambda s: "", now=NOW) == "Abgebrochen."


# ---------- jobs ----------





# ---------- routines ----------







# ---------- approvals ----------

class Seq:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0

    def ask(self, req):
        self.asked += 1
        return self.answers.pop(0)


def test_always_allow_is_remembered_across_labels():
    ap = Seq("always")
    b = broker.Broker(ap, policy="ask")
    assert b.check("apple", "Notiz «Einkauf» anlegen", route="apple")
    assert b.check("apple", "Notiz «Steuern» anlegen", route="apple")  # same kind of action, different title: not asked again
    assert ap.asked == 1


def test_not_now_snoozes_for_30_minutes():
    ap = Seq("not_now")
    b = broker.Broker(ap, policy="ask")
    assert not b.check("click", "Senden", app="Mail")
    assert not b.check("click", "Senden", app="Mail")
    assert ap.asked == 1
    b.snoozed = {k: time.time() - 1 for k in b.snoozed}  # 30 minutes later
    ap.answers.append(True)
    assert b.check("click", "Senden", app="Mail") and ap.asked == 2


# ---------- router ----------



def test_router_offers_the_new_routes():
    from spacedive import router

    av = router.available_routes()
    assert {"ask", "apple"} <= set(av) and "routine" not in av


# ---------- open document ----------

def test_document_question_reads_front_file(tmp_path):
    from spacedive.routes import docs

    f = tmp_path / "Offerte.txt"
    f.write_text("Honorar CHF 48'000. Abgabe 20. Dezember.")
    seen = {}

    def chat(system, user, **k):
        seen["user"] = user
        return {"answer": "Abgabe ist am 20. Dezember."}

    assert docs.handle("Wann ist die Abgabe?", find=lambda: f, chat=chat) == "Abgabe ist am 20. Dezember."
    assert "48'000" in seen["user"] and "Offerte.txt" in seen["user"]


@pytest.mark.usefixtures("german")  # asserts the German replies
def test_document_paths_from_ax_and_finder(tmp_path):
    from spacedive.routes import docs

    f = tmp_path / "Plan B.pdf"
    f.write_bytes(b"%PDF-1.4")
    url = "file://" + str(f).replace(" ", "%20")
    assert docs.front_document(lambda s: url if "AXDocument" in s else "") == f
    assert docs.front_document(lambda s: str(f) if "Finder" in s else "missing value", front=lambda: "Finder") == f
    # a web page in front (no AXDocument): a file once selected in Finder is not the document asked about
    assert docs.front_document(lambda s: str(f) if "Finder" in s else "missing value", front=lambda: "Google Chrome") is None
    assert docs.front_document(lambda s: "", front=lambda: "Finder") is None
    assert "kein offenes Dokument" in docs.handle("x", find=lambda: None)


def test_real_pdf_text_extraction(tmp_path):
    from spacedive.routes import docs
    # Build a one-page PDF with real text through Cocoa, then read it back.
    from AppKit import NSMakeRect, NSTextView

    view = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, 400, 200))
    view.setString_("Fluchtweg 1.20 m nach VKF")
    data = view.dataWithPDFInsideRect_(view.bounds())
    p = tmp_path / "vkf.pdf"
    data.writeToFile_atomically_(str(p), True)
    assert "Fluchtweg 1.20 m" in docs.text_of(p)


# ---------- take back control ----------

def test_user_mouse_move_is_a_takeover_but_autodo_moves_are_not():
    from spacedive import control

    own = {"x": 500.0, "y": 300.0, "t": 100.0}
    assert not control.moved_by_user((10, 10), (20, 15), 100.5, own)          # jitter
    assert control.moved_by_user((10, 10), (300, 200), 100.5, own)            # the user moved it
    assert not control.moved_by_user((10, 10), (500, 300), 100.5, own)        # Spacedive's own click target
    assert control.moved_by_user((10, 10), (500, 300), 105.0, own)            # same spot, long after Spacedive


def test_takeover_watch_stops_the_task():
    from spacedive import control

    pts = iter([(0, 0), (0, 0), (400, 400)] + [(400, 400)] * 50)
    hit = []
    from spacedive.act import run_mode

    with run_mode.forced("drive"), control.takeover_watch(every_s=0.01, read=lambda: next(pts), on_takeover=lambda: hit.append(1)) as w:
        for _ in range(100):
            if hit:
                break
            time.sleep(0.01)
    assert w.fired and hit == [1]


def test_browser_uses_signed_in_profile_when_set(monkeypatch):
    import subprocess

    from spacedive.routes import browser

    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "ok", ""))
    monkeypatch.setenv("AUTODO_CHROME_PROFILE", "Default")
    browser.Browser(exe="/bin/echo")._run("snapshot")
    assert calls[-1][:6] == ["/bin/echo", "--session", "jev", "--headed", "--profile", "Default"]
    monkeypatch.delenv("AUTODO_CHROME_PROFILE")
    browser.Browser(exe="/bin/echo")._run("snapshot")
    assert "--profile" not in calls[-1]


