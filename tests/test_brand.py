import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _env(code, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("SPACEDIVE_TAKEOVER", "AUTODO_TAKEOVER"))}
    return subprocess.run([sys.executable, "-c", code], env={**clean, **env}, capture_output=True, text=True, check=True).stdout.split()


def test_spacedive_env_names_win():
    code = "import os, spacedive; print(os.environ['SPACEDIVE_TAKEOVER'], os.environ['AUTODO_TAKEOVER'])"
    assert _env(code, AUTODO_TAKEOVER="1", SPACEDIVE_TAKEOVER="0") == ["0", "0"]


def test_autodo_env_names_still_work():
    code = "import os, spacedive; print(os.environ['SPACEDIVE_TAKEOVER'])"
    assert _env(code, AUTODO_TAKEOVER="1") == ["1"]


def test_package_and_commands_are_spacedive():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert project["project"]["name"] == "spacedive" and (ROOT / "spacedive" / "main.py").exists()
    assert not (ROOT / "jev").exists()
    scripts = project["project"]["scripts"]
    assert scripts["spacedive"] == "spacedive.main:main"
    assert all(name == "autodo" or name.startswith("spacedive") for name in scripts)
    assert all(target.startswith("spacedive.") for target in scripts.values())


def test_every_vendored_license_is_in_the_notices():
    notices = (ROOT / "THIRD-PARTY-NOTICES.md").read_text()
    licenses = sorted((ROOT / "vendor").glob("*/LICENSE"))
    assert licenses
    for lic in licenses:
        copyright_line = next(line for line in lic.read_text().splitlines() if line.startswith("Copyright"))
        assert copyright_line in notices, lic
    sections = notices.count("Permission is hereby granted, free of charge")
    assert sections == len(re.findall(r"^## ", notices, flags=re.M)) and sections >= 4


def test_overlay_names_its_notice():
    src = (ROOT / "apps/mac/buddy/OverlayWindow.swift").read_text()
    assert "THIRD-PARTY-NOTICES.md" in src
    assert "apps/mac/buddy/OverlayWindow.swift" in (ROOT / "THIRD-PARTY-NOTICES.md").read_text()
