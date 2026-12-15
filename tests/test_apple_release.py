"""Release signing for the Mac app: entitlements, Info.plist, inside-out signing, notarization flow, verification.

No certificate needed: codesign / xcrun are stubbed, except one real ad-hoc + hardened-runtime signing of a tiny
bundle (skipped without clang/codesign). Nothing touches a keychain, Gatekeeper or permissions.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "apps" / "mac" / "app"
ENT = APP_DIR / "Spacedive.entitlements"
mac = pytest.mark.skipif(sys.platform != "darwin", reason="macOS tools")


def _exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


# ---------------------------------------------------------------------------------------------------- entitlements
def test_entitlements_are_the_minimal_set():
    ents = plistlib.loads(ENT.read_bytes())
    assert ents == {
        "com.apple.security.cs.disable-library-validation": True,   # libpython + wheels are not signed by our team
        "com.apple.security.device.audio-input": True,
        "com.apple.security.device.camera": True,
        "com.apple.security.automation.apple-events": True,
    }
    for never in ("get-task-allow", "allow-jit", "allow-unsigned-executable-memory", "allow-dyld-environment-variables",
                  "app-sandbox"):
        assert never not in ENT.read_text().split("-->")[-1]


# ---------------------------------------------------------------------------------------------------- Info.plist
@mac
def test_info_plist_has_identity_usage_strings_and_agent_flag(tmp_path):
    out = subprocess.run(["sh", str(APP_DIR / "info-plist.sh"), "Spacedive", "app.spacedive", "0.5.0", "42"],
                         capture_output=True, check=True).stdout
    (tmp_path / "Info.plist").write_bytes(out)
    subprocess.run(["plutil", "-lint", "-s", str(tmp_path / "Info.plist")], check=True)
    p = plistlib.loads(out)
    assert p["CFBundleIdentifier"] == "app.spacedive"
    assert p["CFBundleExecutable"] == "Spacedive"
    assert (p["CFBundleShortVersionString"], p["CFBundleVersion"]) == ("0.5.0", "42")
    assert p["LSUIElement"] is True
    for key in ("NSMicrophoneUsageDescription", "NSCameraUsageDescription", "NSSpeechRecognitionUsageDescription",
                "NSAppleEventsUsageDescription"):
        assert p[key].startswith("Spacedive ")
    assert "SUFeedURL" not in p and "SUPublicEDKey" not in p


@mac
def test_info_plist_sparkle_keys_and_escaping():
    env = dict(os.environ, SPARKLE_FEED_URL="https://example.com/appcast.xml?a=1&b=2", SPARKLE_PUBLIC_ED_KEY="abc=")
    out = subprocess.run(["sh", str(APP_DIR / "info-plist.sh"), "A&B", "app.ab", "1"], capture_output=True, check=True,
                         env=env).stdout
    p = plistlib.loads(out)
    assert p["SUFeedURL"] == "https://example.com/appcast.xml?a=1&b=2"
    assert p["SUPublicEDKey"] == "abc="
    assert p["CFBundleName"] == "A&B"


def test_build_script_uses_the_plist_generator_and_never_signs_deep():
    s = (APP_DIR / "build.sh").read_text()
    assert "info-plist.sh" in s and "sign-app.sh" in s
    signing = [ln for ln in s.splitlines() if "codesign" in ln and not ln.lstrip().startswith("#")]
    assert not any("--deep" in ln for ln in signing), signing


def test_build_refuses_notarize_without_developer_id(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "SPACEDIVE_DEVELOPER_ID"}
    r = subprocess.run(["zsh", str(APP_DIR / "build.sh"), "--notarize", "profile"], capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "--developer-id" in r.stderr


# ---------------------------------------------------------------------------------------------------- sign-app.sh
def _fake_bundle(tmp_path: Path) -> Path:
    app = tmp_path / "Spacedive.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources" / "src" / "bin").mkdir(parents=True)
    (app / "Contents" / "Frameworks" / "Sparkle.framework" / "Versions" / "B" / "XPCServices" / "Installer.xpc").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.spacedive",
                                                                  "CFBundleExecutable": "Spacedive"}))
    for rel in ("Contents/MacOS/Spacedive", "Contents/MacOS/spacedive-buddy",
                "Contents/Frameworks/Sparkle.framework/Versions/B/Sparkle",
                "Contents/Frameworks/Sparkle.framework/Versions/B/XPCServices/Installer.xpc/Installer"):
        (app / rel).write_text("MACHO")
    (app / "Contents" / "Resources" / "src" / "a.py").write_text("print(1)\n")
    return app


def _stubs(tmp_path: Path) -> dict[str, str]:
    log = tmp_path / "codesign.log"
    cs = _exe(tmp_path / "codesign", f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\n')
    fc = _exe(tmp_path / "file", '#!/bin/sh\n[ "$(head -c5 "$3")" = MACHO ] && echo application/x-mach-binary || echo text/plain\n')
    return dict(os.environ, CODESIGN=str(cs), FILE_CMD=str(fc))


@mac
def test_sign_app_inside_out_with_developer_id(tmp_path):
    app = _fake_bundle(tmp_path)
    env = _stubs(tmp_path)
    subprocess.run(["sh", str(APP_DIR / "sign-app.sh"), str(app), "--identity", "Developer ID Application: X (TEAM123456)",
                    "--entitlements", str(ENT)], check=True, env=env, capture_output=True)
    calls = (tmp_path / "codesign.log").read_text().splitlines()
    sign_calls = [c for c in calls if "--sign" in c]
    targets = [c.rsplit(" ", 1)[1] for c in sign_calls]
    # the app itself is signed last, and only it gets entitlements
    assert targets[-1] == str(app)
    assert all("--entitlements" not in c for c in sign_calls[:-1]) and "--entitlements" in sign_calls[-1]
    # every piece: hardened runtime + secure timestamp, never --deep
    for c in sign_calls:
        assert "--options runtime" in c and "--timestamp" in c and "--timestamp=none" not in c and "--deep" not in c
    # inside-out: the XPC service before the framework, the framework before the app; loose helper has an identifier
    xpc = next(i for i, t in enumerate(targets) if t.endswith("Installer.xpc"))
    fw = next(i for i, t in enumerate(targets) if t.endswith("Sparkle.framework"))
    assert xpc < fw < len(targets) - 1
    assert any("--identifier app.spacedive.spacedive-buddy" in c for c in sign_calls)
    assert not any(t.endswith("MacOS/Spacedive") for t in targets)  # the main executable is signed with the bundle
    assert calls[-1].startswith("--verify --strict --deep")


@mac
def test_sign_app_adhoc_has_no_timestamp_and_hardened_is_optional(tmp_path):
    app = _fake_bundle(tmp_path)
    env = _stubs(tmp_path)
    subprocess.run(["sh", str(APP_DIR / "sign-app.sh"), str(app), "--identity", "-"], check=True, env=env)
    sign_calls = [c for c in (tmp_path / "codesign.log").read_text().splitlines() if "--sign" in c]
    assert all("--timestamp=none" in c and "runtime" not in c for c in sign_calls)


@mac
def test_sign_app_needs_an_identity(tmp_path):
    app = _fake_bundle(tmp_path)
    r = subprocess.run(["sh", str(APP_DIR / "sign-app.sh"), str(app)], env=_stubs(tmp_path), capture_output=True, text=True)
    assert r.returncode == 2 and "--identity" in r.stderr


@mac
@pytest.mark.skipif(not (shutil.which("clang") and shutil.which("codesign")), reason="needs clang and codesign")
def test_real_adhoc_hardened_signing_passes_verify(tmp_path):
    """A real bundle (main + helper Mach-O), signed ad-hoc with the hardened runtime and our entitlements."""
    app = tmp_path / "Probe.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources" / "bin").mkdir(parents=True)
    src = tmp_path / "m.c"
    src.write_text("int main(void){return 0;}\n")
    subprocess.run(["clang", "-o", str(app / "Contents/MacOS/Probe"), str(src)], check=True)
    subprocess.run(["clang", "-o", str(app / "Contents/MacOS/helper"), str(src)], check=True)
    os.symlink("../../MacOS/helper", app / "Contents/Resources/bin/helper")
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.probe",
                                                                  "CFBundleExecutable": "Probe",
                                                                  "CFBundlePackageType": "APPL"}))
    subprocess.run(["sh", str(APP_DIR / "sign-app.sh"), str(app), "--identity", "-", "--hardened", "--entitlements",
                    str(ENT)], check=True, capture_output=True)
    r = subprocess.run(["sh", str(APP_DIR / "verify.sh"), str(app), "--hardened", "--entitlements", str(ENT)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 Mach-O files signed, hardened runtime" in r.stdout
    # the helper reached through a symlink is the same signed file
    assert subprocess.run(["codesign", "--verify", "--strict", str(app / "Contents/Resources/bin/helper")]).returncode == 0
    # a file added later (like __pycache__) breaks the seal, which verify.sh reports
    (app / "Contents" / "Resources" / "added.pyc").write_text("x")
    assert subprocess.run(["sh", str(APP_DIR / "verify.sh"), str(app)], capture_output=True).returncode != 0


# ---------------------------------------------------------------------------------------------------- notarize.sh
def _xcrun(tmp_path: Path, status: str) -> dict[str, str]:
    log = tmp_path / "xcrun.log"
    x = _exe(tmp_path / "xcrun", f"""#!/bin/sh
printf '%s\\n' "$*" >> "{log}"
case "$1 $2" in
  "notarytool submit") echo '{{"id":"abc-123","status":"{status}","message":"done"}}' ;;
  "notarytool log") for a in "$@"; do last="$a"; done; echo '{{"issues":[{{"path":"x","message":"The binary is not signed."}}]}}' > "$last" ;;
  "stapler staple"|"stapler validate") echo "The staple and validate action worked!" ;;
esac
""")
    d = _exe(tmp_path / "ditto", f'#!/bin/sh\nprintf "ditto %s\\n" "$*" >> "{log}"\nfor a in "$@"; do last="$a"; done; : > "$last"\n')
    env = dict(os.environ, XCRUN=str(x), DITTO=str(d))
    for k in ("NOTARY_PROFILE", "NOTARY_KEY_PATH", "NOTARY_KEY_ID", "NOTARY_ISSUER"):
        env.pop(k, None)
    return env


@mac
def test_notarize_app_zips_submits_and_staples(tmp_path):
    app = tmp_path / "Spacedive.app"
    (app / "Contents").mkdir(parents=True)
    env = _xcrun(tmp_path, "Accepted")
    r = subprocess.run(["sh", str(APP_DIR / "notarize.sh"), str(app), "--profile", "spacedive"], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    log = (tmp_path / "xcrun.log").read_text()
    assert "ditto -c -k --sequesterRsrc --keepParent" in log
    assert "notarytool submit" in log and "--keychain-profile spacedive" in log and "--wait" in log
    assert f"stapler staple {app}" in log and f"stapler validate {app}" in log


@mac
def test_notarize_rejected_prints_log_and_fails(tmp_path):
    dmg = tmp_path / "Spacedive.dmg"
    dmg.write_text("dmg")
    env = _xcrun(tmp_path, "Invalid")
    env.update(NOTARY_KEY_PATH=str(tmp_path / "k.p8"), NOTARY_KEY_ID="KEY1234567", NOTARY_ISSUER="uuid")
    r = subprocess.run(["sh", str(APP_DIR / "notarize.sh"), str(dmg)], env=env, capture_output=True, text=True)
    assert r.returncode == 1
    assert "The binary is not signed." in r.stderr
    log = (tmp_path / "xcrun.log").read_text()
    assert "--key-id KEY1234567" in log and "notarytool log abc-123" in log and "stapler staple" not in log
    assert (tmp_path / "Spacedive.dmg.notary-log.json").exists()


@mac
def test_notarize_without_credentials_explains(tmp_path):
    dmg = tmp_path / "Spacedive.dmg"
    dmg.write_text("dmg")
    r = subprocess.run(["sh", str(APP_DIR / "notarize.sh"), str(dmg)], env=_xcrun(tmp_path, "Accepted"),
                       capture_output=True, text=True)
    assert r.returncode == 2 and "store-credentials" in r.stderr


@mac
def test_notarize_zip_is_not_stapled(tmp_path):
    z = tmp_path / "Spacedive-app.zip"
    z.write_text("zip")
    env = _xcrun(tmp_path, "Accepted")
    r = subprocess.run(["sh", str(APP_DIR / "notarize.sh"), str(z), "--profile", "p"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "cannot be stapled" in r.stderr
    assert "stapler" not in (tmp_path / "xcrun.log").read_text()


# ---------------------------------------------------------------------------------------------------- the rest
def test_entry_keeps_bytecode_out_of_the_signed_bundle():
    s = (ROOT / "apps" / "mac" / "scripts" / "spacedive-entry.py").read_text()
    head = s[: s.index("ROOT = Path(")]
    assert "sys.pycache_prefix" in head and ".app/Contents/" in head


def test_release_workflow_is_gated_on_secrets():
    wf = (ROOT / ".github" / "workflows" / "release-macos.yml").read_text()
    assert "needs.gate.outputs.ready == 'true'" in wf
    for secret in ("MACOS_DEVELOPER_ID_P12", "MACOS_SIGN_IDENTITY", "NOTARY_API_KEY_P8", "NOTARY_KEY_ID", "NOTARY_ISSUER"):
        assert f"secrets.{secret}" in wf
    assert "--notarize env" in wf and "delete-keychain" in wf
    assert "${{ secrets." not in "".join(ln for ln in wf.splitlines() if ln.strip().startswith("run:"))


def test_release_doc_stays_private():
    if not (ROOT / "tools" / "make_public.py").exists():
        pytest.skip("the publish tool is not part of the public copy")
    s = (ROOT / "tools" / "make_public.py").read_text()
    assert '"docs/APPLE-RELEASE.md"' in s
