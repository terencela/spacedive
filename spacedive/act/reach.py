"""Reaching what a click opened, what is out of view, and not walking in circles. Pure functions on observed screens.

* ``appeared``: after a click, the text items that just showed up (a web dropdown's options, a custom context menu,
  a hover submenu) are offered as clicks, even when they are plain text with no button role. Controls that just
  appeared (a dialog's buttons, a native menu's items) are marked ``appeared`` so the decision acts there first.
* ``far``: a control or text the goal names that is outside the view (below the fold, past a carousel's edge) is
  offered as a click; the desktop scrolls it into view first (``offscreen``).
* ``backward``: a control that took the run back to a screen it had already seen (re-clicking an open menu's title
  closes it) is not offered again from the same screen.

Works on any app's AX screen (spacedive/see/desktop.py) and on the eval harness (spacedive/evals), nothing page-specific.
"""
from __future__ import annotations

import re
from typing import Any

MAX_APPEARED = 30
MAX_FAR = 4
NEW_SHARE = 0.5  # more than this share of controls new = a new page, not a popup: nothing is marked
STOP = frozenset("""a an the to of in on at for and or with from by into onto it its this that then please my your me
click tap press select choose pick open set make give check mark put go find show scroll down up item items button
der die das den dem ein eine und oder mit von zu im in auf bitte klick klicke wähle öffne""".split())
_WORD = re.compile(r"[\w]+", re.UNICODE)


def key(kind: str, label: str) -> str:
    """The loop/avoid key of an executed action. A right- or double-click counts as the click on that control, so
    "did nothing" and loop memory also cover the plain click the decision would offer next (same label, kind click)."""
    label = str(label or "")
    if kind in ("right_click", "double_click"):
        for verb in ("Right-click ", "Double-click "):
            if label.startswith(verb):
                label = label[len(verb):]
        kind = "click"
    return f"{kind}:{label}"


def number_twins(acts: list[dict[str, Any]], only: Any = None) -> None:
    """Controls with the same label (five "★", three "+", two "Delete") get "(2 of 5)" in reading order: the model can
    tell them apart, and "did nothing" / loop memory is about that one control, not all of them."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for a in acts:
        if a.get("kind") in ("click", "fill") and a.get("label") and (only is None or only(a)):
            groups.setdefault((a["kind"], a["label"]), []).append(a)
    for (_, label), same in groups.items():
        if 2 <= len({a.get("node", a.get("id")) for a in same}) <= 24:
            for i, a in enumerate(same, 1):
                a["label"] = f"{label} ({i} of {len(same)})"


def _lines(screen: dict[str, Any]) -> set[str]:
    out = {str(a.get("label") or "").strip() for a in screen.get("actions") or []}
    out |= {str(a.get("label") or "").strip() for a in screen.get("drag_nodes") or []}
    out |= {ln.strip() for ln in str(screen.get("text") or "").splitlines()}
    out.discard("")
    return out


def _area(rect: dict[str, Any]) -> float:
    return float(rect.get("w") or 0) * float(rect.get("h") or 0)


def _contains(outer: dict[str, Any], inner: dict[str, Any]) -> bool:
    cx, cy = inner["x"] + inner["w"] / 2, inner["y"] + inner["h"] / 2
    return outer is not inner and outer["x"] <= cx <= outer["x"] + outer["w"] and outer["y"] <= cy <= outer["y"] + outer["h"] \
        and _area(outer) > _area(inner) * 1.5


def appeared(before: dict[str, Any] | None, screen: dict[str, Any], carry: set[str] | None = None) -> list[dict[str, Any]]:
    """Text items new since the screen the last action was taken on, as click actions ("p1" …). `carry`: labels
    offered so last time that are still shown (the popup is still open after a re-read)."""
    if not before or before.get("pid") != screen.get("pid") or before.get("title") != screen.get("title"):
        return []
    old = _lines(before)
    now = _lines(screen)
    if old and len(old & now) < 0.5 * len(old):
        return []  # most of the screen is gone: a new page or view, not a popup over the same one
    have = {str(a.get("label") or "") for a in screen.get("actions") or [] if a.get("kind") in ("click", "fill")}
    view = screen.get("view") or {}
    view_area = float(view.get("w") or 0) * float(view.get("h") or 0)
    cands: list[dict[str, Any]] = []
    for dn in screen.get("drag_nodes") or []:
        label = str(dn.get("label") or "").strip()
        rect = dn.get("rect")
        if not label or not rect or dn.get("node") is None or label in have:
            continue
        if len(label) > 80 or len(label.split()) > 10:
            continue
        if label in old and label not in (carry or set()):
            continue
        if view_area and _area(rect) / view_area > 0.15:
            continue
        cands.append(dn)
    # A container whose label is its items' text ("Low Medium High") is not an item: keep the innermost ones.
    leaves = [c for c in cands if not any(_contains(c["rect"], o["rect"]) for o in cands)]
    out = []
    for dn in leaves[:MAX_APPEARED]:
        out.append({"id": f"p{len(out) + 1}", "kind": "click", "node": dn["node"], "role": "option", "label": dn["label"].strip(),
                    "rect": dn["rect"], "value": "", "appeared": True})
    return out


def _tokens(text: str) -> list[str]:
    return [t for t in _WORD.findall(str(text or "").lower()) if t]


def score(label: str, goal: str) -> float:
    """How exactly the goal names this label: share of the label's words in the goal; every number must match."""
    words = _tokens(label)
    if not words:
        return 0.0
    want = set(_tokens(goal))
    nums = [w for w in words if w.isdigit()]
    if nums and not all(n in want for n in nums):
        return 0.0
    content = [w for w in words if w not in STOP]
    hit = [w for w in content if w in want]
    if not hit and not (nums and all(n in want for n in nums)):
        return 0.0
    return (len([w for w in words if w in want]) / len(words))


def far(screen: dict[str, Any], goal: str) -> list[dict[str, Any]]:
    """Out-of-view items the goal names ("check Item 73", "click card 12", "Load more results"), best first."""
    shown = {str(a.get("label") or "").lower() for a in screen.get("actions") or [] if a.get("kind") in ("click", "fill")}
    scored = []
    for a in screen.get("offscreen") or []:
        label = str(a.get("label") or "")
        if label.lower() in shown:
            continue
        s = score(label, goal)
        if s >= 0.5:
            scored.append((s, a))
    if not scored:
        return []
    best = max(s for s, _ in scored)
    keep = [a for s, a in scored if s >= best - 1e-9][:MAX_FAR]
    return [{**a, "id": f"o{i + 1}", "kind": "click", "offscreen": True} for i, a in enumerate(keep)]


def extend(screen: dict[str, Any], before: dict[str, Any] | None, goal: str, carry: set[str] | None = None) -> dict[str, Any]:
    """The observed screen plus: text items that just appeared, controls marked as just appeared, named items out
    of view. The fingerprint stays the observed one (all of this follows from the screen and the last action)."""
    if not isinstance(screen, dict) or "actions" not in screen:
        return screen
    added = appeared(before, screen, carry) + far(screen, goal)
    acts = [dict(a) for a in screen["actions"]]
    number_twins(acts, only=lambda a: a.get("source") == "vision")  # on-device elements (AX ones are numbered already)
    if before and before.get("pid") == screen.get("pid") and before.get("title") == screen.get("title"):
        old = {str(a.get("label") or "") for a in before.get("actions") or []}
        mine = [a for a in acts if a.get("kind") in ("click", "fill")]
        new = [a for a in mine if str(a.get("label") or "") not in old]
        if new and len(new) <= max(1, NEW_SHARE * len(mine)):
            ids = {id(a) for a in new}
            acts = [{**a, "appeared": True} if id(a) in ids else a for a in acts]
    if not added and acts == screen["actions"]:
        return screen
    # Offered right after the screen's own controls, before scroll / wait / keys / apps.
    n = sum(1 for a in acts if a.get("kind") in ("click", "fill"))
    out = {**screen, "actions": acts[:n] + added + acts[n:]}
    popup = [a["label"] for a in added if a.get("appeared")]
    if popup and not screen.get("popup"):
        out["popup"] = " · ".join(popup)[:240]
    return out


def via(target: dict[str, Any], last: dict[str, Any] | None) -> dict[str, float] | None:
    """Into a submenu that opened beside the item just used: glide along that item's row first, then to the target,
    so a hover menu does not close on the way. None when the target is below/above (a dropdown) or no rect is known."""
    r, p = target.get("rect"), (last or {}).get("rect")
    if not r or not p or not target.get("appeared"):
        return None
    tx, ty = r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
    px, py = p["x"] + p["w"] / 2, p["y"] + p["h"] / 2
    beside = tx > p["x"] + p["w"] or tx < p["x"]
    if not beside or abs(ty - py) < 2:
        return None
    return {"x": tx, "y": py}


def backward(history: list[dict[str, Any]], fp: str | None, now_fp: str | None = None) -> set[str]:
    """Keys of actions taken on screen `fp` that led back to a screen first seen earlier (a cycle). Keys repeat on purpose
    (arrows, digits) and are never ruled out."""
    if not fp:
        return set()
    now_fp = now_fp or fp
    out: set[str] = set()
    first: dict[str, int] = {}  # screen → when it was first seen
    steps = [h for h in history if h.get("from_fp")]
    for i, h in enumerate(steps):
        first.setdefault(h["from_fp"], i)
    first.setdefault(now_fp, len(steps))
    for i, h in enumerate(steps):
        to = steps[i + 1]["from_fp"] if i + 1 < len(steps) else now_fp
        # Backward: it led to a screen first seen before this one (closed what was opened, undid the toggle).
        if h["from_fp"] == fp and to != fp and first[to] < first[fp] \
                and h.get("kind") in ("click", "menu", "fill", "right_click", "double_click"):
            out.add(key(str(h.get("kind")), str(h.get("action") or "")))
    return out
