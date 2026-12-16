"""In-page requests reach the screen loop; exact ones stay fast (spacedive/brain/settle.py, spacedive/router.on_page, shape_actions).

The intent answers are kept answers of the real model (tests/fixtures/inpage/intent_answers.json, three per request,
recorded with scripts/bench_inpage.py --record); the screens are fixtures shaped like spacedive.see.desktop observations.
No network, nothing clicked.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from spacedive.brain import brain as B, guard, settle
from spacedive.brain.brain import Plan

FIX = Path(__file__).parent / "fixtures" / "inpage"
CASES = json.loads((FIX / "requests.json").read_text())
KEPT = json.loads((FIX / "intent_answers.json").read_text())
TITLES = {"linkedin_de": "(3) Feed | LinkedIn", "linkedin_en": "(3) Feed | LinkedIn", "linkedin_unread": "Anna Meier | LinkedIn",
          "youtube_results": "lofi - YouTube", "github_repo": "anna-meier/notes: Plain notes · GitHub"}


def _plan(text: str, action: str, conf: float = 0.95, **args) -> Plan:
    return Plan(text, action, conf, {"compound": False, "addressed": 0.95, **args}, {"x": 1})


def _settled(case: dict, answers: dict) -> Plan:
    plan = B.Brain._to_plan(None, case["text"], answers, B.text_candidates(case["text"]), 0)  # type: ignore[arg-type]
    plan = settle.settle(plan, front=case["front"], title=TITLES.get(case.get("screen", ""), ""))
    return guard.reroute(plan)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_every_kept_answer_lands_right(case):
    from spacedive import router

    for n, answers in enumerate(KEPT[case["id"]]["runs"]):
        plan = _settled(case, answers)
        want = case["expect"].split("|")
        if plan.action == "task":
            route = "screen" if plan.args.get("screen_only") else router.on_page(
                KEPT[case["id"]]["routes"][n % 2], case["text"], front=case["front"], title=TITLES.get(case.get("screen", ""), ""))
            assert route in ("screen", "desktop", "script", "apple") and ("screen" in want or "task" in want or "apple" in want), (n, route)
            if case["front"] == "Safari":
                assert route in ("screen", "desktop"), (n, route)  # never "ask" (answers only) or "browser" (another browser)
        elif plan.action == "open_website" and case.get("page"):
            assert case["page"] in plan.args["url"], plan.args
        else:
            assert plan.action in want, (n, plan)
            assert plan.action != "none" or "none" in want


def test_in_page_requests_never_open_another_app():
    for c in CASES:
        if not c["expect"].startswith("screen"):
            continue
        for answers in KEPT[c["id"]]["runs"]:
            plan = _settled(c, answers)
            assert plan.action not in ("open_app", "system", "media", "scroll"), (c["id"], plan)


def test_a_url_keeps_its_path():
    plan = settle.settle(_plan("go to linkedin.com/in/anna-meier", "open_website", 1.0, site="linkedin",
                               url="https://www.linkedin.com"), front="Safari", title="")
    assert plan.action == "open_website" and plan.args["url"] == "https://linkedin.com/in/anna-meier"
    plan = settle.settle(_plan("go to youtube dot com", "open_website", 1.0, site="youtube"), front="Finder", title="")
    assert plan.args["url"] == "https://www.youtube.com"


def test_open_app_only_by_its_name():
    assert settle.settle(_plan("open chrome", "open_app", app="Google Chrome"), front="Finder").action == "open_app"
    assert settle.settle(_plan("öffne die Systemeinstellungen", "open_app", app="System Settings"), front="Finder").action == "open_app"
    for said, app in [("geh zu meinen Kontakten", "Contacts"), ("zeig mir meine Mitteilungen", "Messages"),
                      ("go to my connections", "Contacts"), ("öffne die Notiz Einkaufsliste", "Notes")]:
        plan = settle.settle(_plan(said, "open_app", 0.99, app=app), front="Finder", title="")
        assert plan.action == "task" and plan.args["screen_only"], said
    plan = settle.settle(_plan("open linkedin", "open_app", 0.5, app="none"), front="Finder", title="")
    assert plan.action == "open_website" and plan.args["url"] == "https://www.linkedin.com"


def test_words_must_carry_the_action():
    cases = [("show my notifications", "system", {"op": "show_desktop"}), ("play the first video", "media", {"op": "play_pause"}),
             ("scroll to the comments", "scroll", {"direction": "down", "amount": "page"}),
             ("go to the jobs page", "open_website", {"site": "jobs.com", "url": "https://jobs.com"}),
             ("zeig mir die Bildschirme", "system", {"op": "show_desktop"}), ("find the invoice from Acme", "web_search", {})]
    for said, act, args in cases:
        plan = settle.settle(_plan(said, act, 0.98, **args), front="Finder", title="")
        assert plan.action == "task" and plan.args["screen_only"], said
    keep = [("show the desktop", "system", {"op": "show_desktop"}), ("pause the music", "media", {"op": "play_pause"}),
            ("mach lauter", "volume", {"op": "up"}), ("close this tab", "shortcut", {"shortcut": "close_tab_or_window"}),
            ("select all", "shortcut", {"shortcut": "select_all"}), ("search youtube for cats", "web_search", {}),
            ("reopen the last closed tab", "shortcut", {"shortcut": "reopen_closed_tab"})]
    for said, act, args in keep:
        assert settle.settle(_plan(said, act, 0.98, **args), front="Safari", title="").action == act, said


def test_unsure_answers_look_at_the_screen():
    plan = settle.settle(_plan("open a new tab", "new_item", 0.5, kind="tab"), front="Safari", title="")
    assert plan.action == "task" and plan.args["screen_only"]
    assert settle.settle(_plan("open a new tab", "new_item", 0.7, kind="tab"), front="Safari", title="").action == "new_item"


def test_none_said_to_the_computer_looks_at_the_screen():
    assert settle.settle(_plan("my connections", "none", 0.9, addressed=0.9), front="Safari", title="").action == "task"
    assert settle.settle(_plan("it might rain later", "none", 0.9, addressed=0.05), front="Safari", title="").action == "none"


def test_known_pages_of_the_site_in_front():
    for said in ("go to my connections", "geh zu meinen Kontakten", "zeig meine Kontakte"):
        plan = settle.settle(_plan(said, "task", 0.5), front="Safari", title="Anna Meier | LinkedIn")
        assert plan.action == "open_website" and plan.args["url"].endswith("/mynetwork/invite-connect/connections/"), said
    plan = settle.settle(_plan("show my messages on linkedin", "open_website", 0.35, site="linkedin"), front="Finder", title="")
    assert plan.args["url"] == "https://www.linkedin.com/messaging/"
    # another site in front, or an app in front: no guess
    assert settle.settle(_plan("go to my connections", "task", 0.5), front="Safari", title="lofi - YouTube").action == "task"
    assert settle.settle(_plan("go to my connections", "task", 0.5), front="Finder", title="X | LinkedIn").action == "task"
    # a click on the page stays a click
    assert settle.settle(_plan("click on my network", "task", 0.9), front="Safari", title="Feed | LinkedIn").action == "task"


def test_points_in_page():
    for said in ("click the settings tab", "open the second result", "klick auf das zweite Ergebnis", "öffne das Menü",
                 "scroll to the comments", "tap sign in", "select the first file"):
        assert settle.points_in_page(said), said
    for said in ("close this tab", "next tab", "select all", "scroll down", "open a new tab", "reopen the last closed tab",
                 "next song", "scroll to the top", "open Safari"):
        assert not settle.points_in_page(said), said


def test_compound_is_left_for_the_split():
    plan = _plan("go to youtube and search for cats", "open_website", 0.9, site="youtube", url="https://www.youtube.com")
    plan.args["compound"] = True
    assert settle.settle(plan, front="Safari", title="") is plan


def test_browser_route_not_for_the_page_in_front():
    from spacedive import router

    assert router.on_page("browser", "go to my connections", front="Safari", title="feed | linkedin") == "desktop"
    assert router.on_page("browser", "go to the jobs page", front="Safari", title="feed | linkedin") == "desktop"
    assert router.on_page("browser", "go to my connections", front="Finder", title="") == "browser"
    assert router.on_page("browser", "go to youtube", front="Safari", title="feed | linkedin") == "browser"
    assert router.on_page("browser", "search the web for flights to Rome", front="Safari", title="x | linkedin") == "browser"
    assert router.on_page("script", "go to my connections", front="Safari", title="") == "script"


def test_screen_flag_skips_the_route_model():
    from spacedive import router

    def no_model(*_a, **_k):
        raise AssertionError("the route model must not be asked")

    assert router.handle("go to my connections", available={"desktop": "", "browser": ""}, chat=no_model, screen=True) is None


def test_dry_run_screen_task_is_planned_on_the_screen(monkeypatch):
    from spacedive import main as jmain, router

    monkeypatch.setattr(router, "decide", lambda *a, **k: (_ for _ in ()).throw(AssertionError("route model asked")))
    monkeypatch.setattr(jmain, "run_task", lambda goal, *a, **k: f"planned {goal}")
    plan = _plan("go to my connections", "task", 0.5, screen_only=True)
    assert jmain.execute(plan, dry=True) == "[dry] planned go to my connections"


def _screen(name: str) -> dict:
    return json.loads((FIX / "screens" / f"{name}.json").read_text())


def test_same_site_tabs_are_not_offered_for_a_page_request():
    from spacedive.act.agent import shape_actions

    st = shape_actions(_screen("linkedin_de"), "go to my connections")
    tabs = [a["label"] for a in st["actions"] if a.get("subrole") == "TabButton"]
    assert not any("LinkedIn" in t for t in tabs), tabs
    assert "wetter zürich - Google Suche" in tabs or tabs == []
    assert any(a["label"] == "Mein Netzwerk" for a in st["actions"])
    # LinkedIn only in other tabs: those stay, switching to one is the way there
    st = shape_actions(_screen("safari_other_tab"), "go to my connections")
    assert any(a.get("subrole") == "TabButton" and "LinkedIn" in a["label"] for a in st["actions"])
    # a request about tabs keeps every tab
    st = shape_actions(_screen("linkedin_de"), "switch to the tab with the job ad")
    assert any(a.get("subrole") == "TabButton" and "Senior Data Engineer" in a["label"] for a in st["actions"])


def test_site_of_titles():
    from spacedive.act.agent import site_of

    assert site_of("(3) Feed | LinkedIn") == "linkedin"
    assert site_of("lofi - YouTube") == "youtube"
    assert site_of("anna-meier/notes: Plain notes · GitHub") == "github"
    assert site_of("Downloads") == ""


def _decision_body(monkeypatch, screen: dict, goal: str) -> dict:
    from spacedive.brain import policy

    sent = {}

    def fake_post(url, key, body, headers=None):
        sent["body"] = body
        ops = list(body["questions"]["operation"]["criteria"])
        answers = {"operation": {"choice": "BLOCKED", "confidence": 1.0, "probabilities": {o: (1.0 if o == "BLOCKED" else 0.0) for o in ops}}}
        return {"answers": answers}

    monkeypatch.setattr(policy, "post_json", fake_post)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    policy.choose(screen, goal, [], text_model=False, vision=False)
    return sent["body"]


def test_menu_operation_names_the_best_matches(monkeypatch):
    from spacedive.act.agent import shape_actions

    body = _decision_body(monkeypatch, shape_actions(_screen("notes"), "pin this note"), "pin this note")
    assert "File › Pin Note" in body["questions"]["operation"]["criteria"]["MENU"] or \
        "File > Pin Note" in body["questions"]["operation"]["criteria"]["MENU"]


def test_a_big_page_never_sends_more_than_255_choices(monkeypatch):
    st = _screen("linkedin_en")
    st["drag_nodes"] = [{"node": 5000 + i, "kind": "drag", "role": "statictext", "label": f"Post line {i}",
                         "rect": {"x": 10, "y": 10 * i, "w": 200, "h": 9}} for i in range(400)]
    body = _decision_body(monkeypatch, copy.deepcopy(st), "go to my connections")
    for name, q in body["questions"].items():
        assert len(q.get("criteria", {})) <= 255, name
