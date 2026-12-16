"""General-agent evals: the real observe → Spacedive decision → act loop on fixtures, with no route and no real app.

* ``axjson``   an AX tree written as JSON (from a fixture or from a page) → the same observed screen the desktop builds.
* ``webdesk``  a headless browser page acting as the whole desktop: the real Agent observes and acts in it.
* ``suite``    the browser tasks (pages in tests/eval_pages) and their checks.
* ``axcases``  decision-only cases on hand-written AX trees of native macOS apps.

Runner: ``scripts/eval_general.py``. Nothing here touches the real screen, mouse or keyboard.
"""
