"""Real failure 15 Dec 2026: "please go to linkedin" / "open LinkedIn" picked the app "none", and
"go to linkedin and search for Skyline" lost its second step."""
from spacedive import main
from spacedive.brain import brain
from spacedive.brain.brain import Plan


def test_known_site_named_without_an_app():
    assert brain.site_in("open LinkedIn") == "linkedin"
    assert brain.site_in("please go to linkedin") == "linkedin"
    assert brain.site_in("open the calculator") is None


def test_two_verbs_joined_is_compound():
    assert brain.looks_compound("go to linkedin and search for Skyline")
    assert brain.looks_compound("open notes and write hello")
    assert not brain.looks_compound("search for salt and pepper")
    assert not brain.looks_compound("open LinkedIn")


def test_vague_part_after_opening_runs_in_that_page():
    p = Plan("search for Skyline", "web_search", 0.9, {"engine": "google", "query": "Skyline"})
    assert main.inside_opened(p, opened=True).action == "task"
    assert main.inside_opened(p, opened=False).action == "web_search"  # alone it is still a web search
    g = Plan("search google for Skyline", "web_search", 0.9, {"engine": "google"})
    assert main.inside_opened(g, opened=True).action == "web_search"  # a named engine wins
    none_app = Plan("search for Skyline", "open_app", 0.7, {"app": "none"})
    assert main.inside_opened(none_app, opened=True).action == "task"
    site = Plan("go to youtube", "open_website", 0.9, {"url": "https://www.youtube.com"})
    assert main.inside_opened(site, opened=True).action == "open_website"


def test_search_after_opening_a_site_uses_its_results_page():
    assert main.search_on("search for Skyline", "linkedin") == "https://www.linkedin.com/search/results/all/?keywords=Skyline"
    assert main.search_on("search for open source agents", "youtube").endswith("search_query=open%20source%20agents")
    assert main.search_on("search for Skyline", "") is None
    assert main.search_on("click the first result", "linkedin") is None


def test_follow_up_task_never_leaves_the_screen():
    p = Plan("click the first result", "none", 0.5, {})
    assert main.inside_opened(p, opened=True).args.get("screen_only") is True
