"""A bad number in .env or the environment never stops Spacedive at import: the default is used instead."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from spacedive import config


@pytest.mark.parametrize("raw,default,want", [
    ("", 6, 6), ("8", 6, 8), (" 12 ", 6, 12), ("6x", 6, 6), ("6.5", 6, 6), ("0,5", 0.35, 0.35), ("0.5", 0.35, 0.5),
    ("nan", 0.35, 0.35), ("inf", 0.35, 0.35), ("1e9", 210, 210),
])
def test_num_falls_back_to_the_default(monkeypatch, raw, default, want):
    monkeypatch.setenv("SPACEDIVE_TEST_NUM", raw)
    got = config._num("SPACEDIVE_TEST_NUM", default)
    assert got == want and type(got) is type(default)


def test_num_range(monkeypatch, capsys):
    monkeypatch.setenv("SPACEDIVE_TEST_NUM", "70000")
    assert config._num("SPACEDIVE_TEST_NUM", 8178, lo=1, hi=65535) == 8178
    assert "SPACEDIVE_TEST_NUM" in capsys.readouterr().err
    monkeypatch.setenv("SPACEDIVE_TEST_NUM", "1.5")
    assert config._num("SPACEDIVE_TEST_NUM", 0.35, lo=0, hi=1) == 0.35


def test_import_survives_bad_values():
    env = {**os.environ, "WHISPER_PORT": "abc", "WHISPER_THREADS": "", "TTS_RATE": "fast", "ACTION_MIN_CONFIDENCE": "high",
           "SPACEDIVE_NO_KEYCHAIN": "1", "SPACEDIVE_ZERO_KEY": "off"}
    out = subprocess.run([sys.executable, "-c", "import spacedive.config as c; print(c.WHISPER_PORT, c.WHISPER_THREADS, c.TTS_RATE, "
                          "c.ACTION_MIN_CONFIDENCE)"], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["8178", "6", "210", "0.35"]
