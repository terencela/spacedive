"""Mac control through the vendored accessibility helper (axhelper.mac), without the langchain Agent.

Uses:
  vendor/axhelper/axhelper/mac/actions.py  — click (AXPress), type_into (AXSetValue)
  vendor/axhelper/axhelper/mac/element.py — MacElementNode wrapper
  vendor/axhelper/axhelper/mac/tree.py    — MacUITreeBuilder (async walk; optional)

Loaded by file path so importing does not pull axhelper/__init__.py (langchain, dotenv).
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

_MAC = Path(__file__).resolve().parents[2] / "vendor" / "axhelper" / "axhelper" / "mac"
if not _MAC.is_dir():
    raise ImportError(f"accessibility helper not vendored at {_MAC}")


def _load(name: str, file: Path) -> ModuleType:
    key = f"_jev_axhelper_mac_{name}"
    if key in sys.modules:
        return sys.modules[key]
    # Parent package stubs so relative imports inside tree.py resolve.
    pkg = "axhelper"
    if pkg not in sys.modules:
        stub = ModuleType(pkg)
        stub.__path__ = [str(_MAC.parent)]  # type: ignore[attr-defined]
        sys.modules[pkg] = stub
    mac_pkg = "axhelper.mac"
    if mac_pkg not in sys.modules:
        stub_mac = ModuleType(mac_pkg)
        stub_mac.__path__ = [str(_MAC)]  # type: ignore[attr-defined]
        sys.modules[mac_pkg] = stub_mac
        setattr(sys.modules[pkg], "mac", stub_mac)
    full = f"axhelper.mac.{name}"
    spec = importlib.util.spec_from_file_location(full, file)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {file}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    sys.modules[key] = mod
    setattr(sys.modules[mac_pkg], name, mod)
    spec.loader.exec_module(mod)
    return mod


_element = _load("element", _MAC / "element.py")
_actions = _load("actions", _MAC / "actions.py")
# tree imports .element; load after element is registered
_tree = _load("tree", _MAC / "tree.py")

MacElementNode = _element.MacElementNode
click = _actions.click
type_into = _actions.type_into
perform_action = _actions.perform_action
MacUITreeBuilder = _tree.MacUITreeBuilder


def wrap_ax(el: Any, role: str = "AXUnknown", pid: int = 0, actions: list[str] | None = None, enabled: bool = True) -> Any:
    """Wrap a live AXUIElement the way axhelper.mac.actions expects."""
    node = MacElementNode(
        role=role,
        identifier=str(id(el)),
        attributes={"actions": list(actions or []), "enabled": enabled},
        is_visible=True,
        app_pid=pid,
    )
    node._element = el
    node.is_interactive = True
    return node


def _stop_check() -> None:
    """A press or a written value is input too: not after a stop (spacedive/act/synth.py checks every event the same way)."""
    from spacedive.act import synth

    if synth.stop_requested():
        raise synth.Stopped("stopped before this press went out")


def ax_click(el: Any, *, role: str = "AXButton", pid: int = 0, actions: list[str] | None = None) -> bool:
    """AXPress / AXConfirm path from the accessibility helper. Not System Events keystroke."""
    _stop_check()
    acts = list(actions or [])
    if not acts:
        try:
            import ApplicationServices as AS  # type: ignore

            err, names = AS.AXUIElementCopyActionNames(el, None)
            if err == 0 and names:
                acts = list(names)
        except Exception:
            acts = ["AXPress"]
    preferred = next((a for a in ("AXPress", "AXClick", "AXConfirm", "AXOpen", "AXShowMenu") if a in acts), None)
    if preferred is None:
        preferred = "AXPress"
        acts = list(set(acts) | {"AXPress"})
    node = wrap_ax(el, role=role, pid=pid, actions=acts)
    return bool(click(node, preferred))


def ax_set_value(el: Any, text: str, *, role: str = "AXTextArea", pid: int = 0, submit: bool = False) -> bool:
    """AXUIElementSetAttributeValue(kAXValueAttribute) from the accessibility helper's type_into."""
    _stop_check()
    acts: list[str] = []
    try:
        import ApplicationServices as AS  # type: ignore

        err, names = AS.AXUIElementCopyActionNames(el, None)
        if err == 0 and names:
            acts = list(names)
    except Exception:
        pass
    node = wrap_ax(el, role=role, pid=pid, actions=acts or ["AXSetValue"], enabled=True)
    return bool(type_into(node, text, submit=submit))
