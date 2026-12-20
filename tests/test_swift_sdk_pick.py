"""Building the buddy on a Mac with only the Command Line Tools: with a macOS 27+ SDK and no SwiftUI macro plugin,
the newest older SDK is used; with Xcode, a plugin, or an SDKROOT set by hand nothing changes
(apps/mac/scripts/swift-sdk.sh). Fake tools on PATH: no compiler runs."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")


def _run(tmp: Path, dev: Path, sdk_version: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    bin_ = tmp / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "xcode-select").write_text(f"#!/bin/sh\necho {dev}\n")
    (bin_ / "xcrun").write_text(f"#!/bin/sh\necho {sdk_version}\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp), **(env_extra or {})}
    script = f'source "{ROOT}/apps/mac/scripts/swift-sdk.sh" && spacedive_pick_sdk; echo "rc=$? sdk=${{SDKROOT:-}}"'
    return subprocess.run(["zsh", "-f", "-c", script], env=env, capture_output=True, text=True, timeout=20)


def _clt(tmp: Path, *sdks: str) -> Path:
    dev = tmp / "CommandLineTools"
    for s in sdks:
        (dev / "SDKs" / f"MacOSX{s}.sdk").mkdir(parents=True)
    return dev


def test_clt_with_a_27_sdk_uses_the_newest_older_one(tmp_path):
    dev = _clt(tmp_path, "15.4", "26", "26.5", "27")
    out = _run(tmp_path, dev, "27.0").stdout
    assert f"rc=0 sdk={dev}/SDKs/MacOSX26.5.sdk" in out


def test_clt_with_a_26_sdk_changes_nothing(tmp_path):
    dev = _clt(tmp_path, "26.5")
    assert "rc=0 sdk=\n" in _run(tmp_path, dev, "26.5").stdout


def test_xcode_changes_nothing(tmp_path):
    xcode = tmp_path / "Xcode.app" / "Contents" / "Developer"
    xcode.mkdir(parents=True)
    assert "rc=0 sdk=\n" in _run(tmp_path, xcode, "27.0").stdout


def test_a_macro_plugin_or_a_hand_set_sdk_wins(tmp_path):
    dev = _clt(tmp_path, "26.5", "27")
    (dev / "usr" / "lib").mkdir(parents=True)
    (dev / "usr" / "lib" / "libSwiftUIMacros.dylib").write_text("")
    assert "rc=0 sdk=\n" in _run(tmp_path, dev, "27.0").stdout
    assert "sdk=/my/sdk" in _run(tmp_path, dev, "27.0", {"SDKROOT": "/my/sdk"}).stdout


def test_no_older_sdk_says_what_to_do(tmp_path):
    dev = _clt(tmp_path, "27")
    r = _run(tmp_path, dev, "27.0")
    assert "rc=1" in r.stdout and "Install Xcode" in r.stderr


def test_every_buddy_build_uses_it():
    for f in ("apps/mac/scripts/build-buddy.sh", "apps/mac/app/build.sh", "install.sh"):
        assert "spacedive_pick_sdk" in (ROOT / f).read_text(), f
