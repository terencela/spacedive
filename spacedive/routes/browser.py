"""Websites through Vercel's agent-browser CLI (replaces Playwright for new work).

The page is read as an accessibility tree with refs (@e1 …); the agent acts on a ref, then
reads again. Same observe → act loop as the desktop. Clicks and fills ask the broker; opening,
reading and snapshots are free.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass

from spacedive import broker

LINE = re.compile(r'^\s*-\s+(?P<role>[\w-]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?[^\n]*?\[[^\]]*\bref=(?P<ref>e\d+)[^\]]*\]')


class BrowserError(RuntimeError):
    pass


@dataclass(frozen=True)
class Element:
    ref: str
    role: str
    name: str


def parse_snapshot(text: str) -> list[Element]:
    out = []
    for line in text.splitlines():
        m = LINE.match(line)
        if m:
            out.append(Element(ref=m.group("ref"), role=m.group("role"), name=(m.group("name") or "").replace('\\"', '"')))
    return out


class Browser:
    def __init__(self, exe: str | None = None, session: str = "jev", cdp: int | str | None = None) -> None:
        self.exe = exe or shutil.which("agent-browser")
        if not self.exe:
            raise BrowserError("agent-browser not found (npm i -g agent-browser)")
        self.session = session
        self.cdp = cdp  # attach to a running Chromium/Electron app on this debugging port instead of agent-browser's own
        self.last: list[Element] = []

    def _run(self, *args: str, timeout: float = 60) -> str:
        head = ["--headed"] if os.environ.get("SPACEDIVE_BROWSER_HEADED", "1") != "0" else []
        # AUTODO_CHROME_PROFILE=Default: reuse your signed-in Chrome profile (logins, cookies).
        profile = os.environ.get("AUTODO_CHROME_PROFILE", "")
        if profile:
            head += ["--profile", profile]
        if self.cdp:
            head = ["--cdp", str(self.cdp)]
        try:
            r = subprocess.run([self.exe, "--session", self.session, *head, *args], capture_output=True, text=True,
                               timeout=timeout)
        except subprocess.TimeoutExpired as e:  # its text is the whole command line: callers get a plain reason
            raise BrowserError("timed out") from e
        if r.returncode != 0:
            raise BrowserError((r.stderr or r.stdout).strip()[:400])
        return r.stdout

    def open(self, url: str) -> str:
        broker.get().check("observe", f"open {url}", route="browser")
        return self._run("open", url)

    def snapshot(self) -> list[Element]:
        self.last = parse_snapshot(self.snapshot_text())
        return self.last

    def snapshot_text(self) -> str:
        self._text = self._run("snapshot", "-i")
        return self._text

    def press(self, key: str) -> str:
        from spacedive.lang import german

        key_de = f"Taste {key}"  # German labels are also what "Always allow" remembers, in every language
        if not broker.get().check("key", key_de if german() else key, route="browser", key=key_de):
            raise BrowserError("Not approved")
        return self._run("press", key)

    def scroll(self, direction: str = "down") -> str:
        broker.get().check("scroll", f"scroll {direction}", route="browser")
        return self._run("scroll", direction)

    def _label(self, ref: str, de: bool = True) -> str:
        el = next((e for e in self.last if e.ref == ref), None)
        if not el:
            return ref
        return f"{el.role} «{el.name}»" if de else f'{el.role} "{el.name}"'

    def click(self, ref: str) -> str:
        from spacedive.lang import german

        key = f"Klick {self._label(ref)}"
        label = key if german() else f"Click {self._label(ref, de=False)}"
        if not broker.get().check("browser", label, route="browser", key=key):
            raise BrowserError("Not approved")
        return self._run("click", f"@{ref.lstrip('@')}")

    def fill(self, ref: str, text: str) -> str:
        from spacedive.lang import german

        if not broker.get().check("fill", self._label(ref, de=german()), detail=text, route="browser", key=self._label(ref)):
            raise BrowserError("Not approved")
        return self._run("fill", f"@{ref.lstrip('@')}", text)

    def close(self) -> None:
        try:
            self._run("close", timeout=15)
        except (BrowserError, subprocess.TimeoutExpired):
            pass
