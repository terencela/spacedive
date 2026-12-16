"""The local trail of the last steps and Report a Problem (spacedive/trail.py): scrubbed, capped at 100, saved as a zip on
this Mac only."""
from __future__ import annotations

import json
import stat
import zipfile

import pytest

from spacedive import trail


@pytest.fixture
def logs(monkeypatch, tmp_path):
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("SPACEDIVE_REPORT_DIR", str(tmp_path / "Downloads"))
    monkeypatch.setenv("SPACEDIVE_NO_REVEAL", "1")
    monkeypatch.delenv("SPACEDIVE_TRAIL", raising=False)
    return tmp_path


def test_each_kind_of_step_is_kept_in_order(logs):
    trail.record("heard", "open my notes")
    trail.record("route", "open_app", app="Notes", confidence=0.9)
    trail.record("action", "click New Note", app="Notes", ok=True, by="auto")
    trail.record("result", "Opened Notes.", ok=True)
    trail.record("error", "tts: timed out")
    rows = trail.steps()
    assert [r["kind"] for r in rows] == ["heard", "route", "action", "result", "error"]
    assert rows[1]["app"] == "Notes" and rows[2]["ok"] is True
    assert stat.S_IMODE(trail.path().stat().st_mode) == 0o600


def test_keys_cards_and_emails_are_hidden(logs):
    key = "sk-or-v1-" + "b" * 40
    trail.record("heard", f"use key {key} and mail anna.muster@example.com, card 4111 1111 1111 1111")
    text = trail.path().read_text()
    assert "b" * 40 not in text and "anna.muster@example.com" not in text and "4111 1111 1111 1111" not in text
    assert "[email hidden]" in text and "[card number hidden]" in text


def test_only_the_last_hundred_are_kept(logs):
    for i in range(260):
        trail.record("heard", f"step {i}")
    rows = trail.steps()
    assert len(rows) == trail.KEEP and rows[-1]["text"] == "step 259"
    assert len(trail.path().read_text().splitlines()) <= trail.KEEP + 20


def test_long_text_is_cut(logs):
    trail.record("result", "x " * 500)
    assert len(trail.steps()[0]["text"]) <= 200


def test_off_keeps_nothing(logs, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TRAIL", "off")
    trail.record("heard", "hello")
    assert not trail.path().exists()


def test_a_broken_folder_never_raises(monkeypatch, tmp_path):
    (tmp_path / "file").write_text("x")
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path / "file" / "logs"))
    trail.record("heard", "hello")  # no exception


def test_report_saves_a_zip_with_the_trail_and_the_version(logs):
    trail.record("heard", "open my notes")
    trail.record("error", "click: no such button")
    out = trail.report()
    assert out.parent == logs / "Downloads" and out.name.startswith("Spacedive-report-") and out.suffix == ".zip"
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["trail.jsonl", "version.txt"]
        rows = [json.loads(x) for x in z.read("trail.jsonl").decode().splitlines()]
        info = z.read("version.txt").decode()
    assert [r["kind"] for r in rows] == ["heard", "error"]
    assert info.startswith("Spacedive ") and "stayed on your Mac" in info


def test_report_works_with_no_trail_yet(logs):
    with zipfile.ZipFile(trail.report()) as z:
        assert z.read("trail.jsonl") == b""


def test_report_never_uploads(logs, monkeypatch):
    import httpx
    import socket

    def no_net(*a, **k):
        raise AssertionError("report must not use the network")

    monkeypatch.setattr(httpx.Client, "send", no_net)
    monkeypatch.setattr(socket.socket, "connect", no_net)
    trail.record("heard", "hello")
    assert "Nothing was sent" in trail.report_and_show() or "Nichts wurde gesendet" in trail.report_and_show()


def test_cli_prints_where_the_zip_is(logs, capsys):
    assert trail.main([]) == 0
    out = capsys.readouterr().out
    assert str(logs / "Downloads") in out and "Nothing was sent" in out


def test_menu_event_saves_and_tells(logs, monkeypatch):
    from spacedive.pointer import buddy

    told = []
    monkeypatch.setattr(buddy, "notice", lambda text: told.append(text) or True)
    buddy._on_event({"event": "report"})
    assert len(told) == 1 and "Spacedive-report-" in told[0]
    assert list((logs / "Downloads").glob("Spacedive-report-*.zip"))


def test_app_errors_and_broker_decisions_land_in_the_trail(logs):
    from spacedive import applog
    from spacedive.broker import AutoApprover, Broker

    applog.error("tts", "voice failed", RuntimeError("boom"))
    Broker(AutoApprover(True), None, policy="risky").check("click", "Next", app="Safari")
    kinds = [r["kind"] for r in trail.steps()]
    assert "error" in kinds and "action" in kinds


def test_a_spoken_command_leaves_heard_route_and_result(logs, monkeypatch):
    from spacedive import main
    from spacedive.brain.brain import Plan

    class B:
        def evaluate(self, u):
            return Plan(action="open_app", args={"app": "Notes"}, confidence=0.9, utterance=u)

    monkeypatch.setattr(main, "execute", lambda plan, dry, speaker: "Opened Notes.")
    monkeypatch.setattr(main, "deliver", lambda *a, **k: None)
    main.handle(B(), None, "open notes please", dry=True)  # an instant command: heard, then its result
    assert [r["kind"] for r in trail.steps()] == ["heard", "result"]
    monkeypatch.setattr(main.fast, "on_final", lambda u, dry=False: None)  # the model path
    main.handle(B(), None, "open notes please", dry=True)
    rows = trail.steps()[2:]
    assert [r["kind"] for r in rows] == ["heard", "route", "result"]
    assert rows[1]["text"] == "open_app" and rows[1]["app"] == "Notes" and rows[2]["text"] == "Opened Notes."
