"""Entry for the Spacedive app.

The app launcher compiles no project path in: it passes SPACEDIVE_SITE (the virtualenv's site-packages) and
SPACEDIVE_HOME (user data). Without them (developer checkout) the repo's own .venv is used. Installed mode also
runs first-start setup (OpenRouter key, permissions) and keeps one instance only.
"""
import os
import site
import sys
from pathlib import Path

# Inside a signed .app, Python must not write __pycache__ next to the bundled source: that breaks the app's code
# signature seal ("a sealed resource is missing or invalid"). Bytecode goes to the user data folder instead.
if ".app/Contents/" in __file__ and not sys.pycache_prefix:
    _home = os.environ.get("AUTODO_HOME") or os.environ.get("SPACEDIVE_HOME")
    if _home:
        sys.pycache_prefix = os.environ["PYTHONPYCACHEPREFIX"] = os.path.join(_home, "pycache")

# A double-click or a login start gets the launcher's default arguments "--shortcut --quiet". "--quiet" there is a
# leftover from the chime-only days: with it the app never spoke a reply (FEEDBACK stayed "ding" and the speaker was
# off), whatever the Voice setting said. The everyday app follows the Voice setting (SPACEDIVE_TALK, AUTODO_VOICE).
if sys.argv[1:] == ["--shortcut", "--quiet"]:
    sys.argv[1:] = ["--shortcut"]

_env = dict(os.environ)
for _p in ("AUTODO_", "SPACEDIVE_"):  # SPACEDIVE_* wins over AUTODO_*
    for _k, _v in _env.items():
        if _k.startswith(_p):
            os.environ["SPACEDIVE_" + _k[len(_p):]] = _v
            os.environ["AUTODO_" + _k[len(_p):]] = _v

ROOT = Path(__file__).resolve().parents[3]
SITE = Path(os.environ["SPACEDIVE_SITE"]) if os.environ.get("SPACEDIVE_SITE") else (
    ROOT / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
if not SITE.is_dir():
    sys.exit(f"Spacedive: no virtualenv at {SITE} (developer: uv sync --offline)")
site.addsitedir(str(SITE))  # also reads the .pth that points at an editable spacedive package
sys.path.insert(0, str(ROOT))

# The Settings window, onboarding and the speech download call back into Python as `<app binary> -m spacedive.settings …`
# (SPACEDIVE_PY is this process's executable, so permission checks run as the app). Without this branch those calls
# fell through to the start-up below, which said "Spacedive is already running" and saved nothing.
HELPER_MODULES = ("spacedive.settings", "spacedive.setup", "spacedive.doctor", "spacedive.accounts", "spacedive.cli", "spacedive.speech_model")
if sys.argv[1:2] == ["-m"]:
    import runpy

    _mod = sys.argv[2] if len(sys.argv) > 2 else ""
    if _mod not in HELPER_MODULES:
        sys.exit(f"Spacedive: -m {_mod or '?'} is not one of {', '.join(HELPER_MODULES)}")
    sys.argv[:] = [_mod, *sys.argv[3:]]
    runpy.run_module(_mod, run_name="__main__", alter_sys=True)
    sys.exit(0)


def _engine_log() -> None:
    """The app's own engine: stdout and stderr have nowhere to go (the launcher leaves them on /dev/null), so every
    printed line — what was heard, the plan, the reply, the errors and tracebacks — goes to a private log file:
    ~/Library/Logs/Spacedive/engine.log (0600, the old one kept as engine.log.1 past 5 MB), keys hidden."""
    if os.environ.get("SPACEDIVE_ENGINE_LOG", "on").lower() in ("off", "0", "no", "false"):
        return
    try:
        if os.isatty(1):
            return
        d = Path(os.environ.get("SPACEDIVE_LOG_DIR") or Path.home() / "Library" / "Logs" / "Spacedive").expanduser()
        d.mkdir(parents=True, exist_ok=True)
        path = d / "engine.log"
        if path.exists() and path.stat().st_size > 5_000_000:
            path.replace(d / "engine.log.1")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.chmod(path, 0o600)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        os.close(fd)
        import faulthandler
        import io
        import time

        class _Lines(io.TextIOWrapper):
            """Each line gets a time stamp and passes through the app log's key hiding before it is written."""

            def write(self, text: str) -> int:  # type: ignore[override]
                try:
                    from spacedive.applog import redact

                    out = redact(text)
                except Exception:  # noqa: BLE001  (logging must never take the app down)
                    out = text
                if out.strip():
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S ")
                    out = "".join(stamp + ln if ln.strip() else ln for ln in out.splitlines(True))
                return super().write(out)

        sys.stdout = _Lines(os.fdopen(1, "wb", buffering=0), encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr = _Lines(os.fdopen(2, "wb", buffering=0), encoding="utf-8", errors="replace", line_buffering=True)
        faulthandler.enable(open(path, "a", encoding="utf-8"))  # noqa: SIM115  (a crash in C still leaves a trace)
        print(f"engine start pid {os.getpid()} args {sys.argv[1:]} code {ROOT}", flush=True)
    except Exception:  # noqa: BLE001
        pass


if os.environ.get("SPACEDIVE_HOME") and sys.argv[1:2] == ["--shortcut"]:
    _engine_log()

if os.environ.get("SPACEDIVE_SELFTEST") == "1":  # imports only: no permissions, no microphone
    import spacedive.main  # noqa: F401
    print("Spacedive selftest ok", sys.version.split()[0])
    sys.exit(0)

if sys.argv[1:2] in (["stop"], ["status"]):  # Spacedive.app/Contents/MacOS/Spacedive stop
    from spacedive import control

    sys.exit(control.main(sys.argv[1:]))

if sys.argv[1:2] == ["doctor"]:  # `spacedive doctor` asks the app itself: permissions belong to the app process
    from spacedive import doctor

    sys.exit(doctor.main(sys.argv[2:]))

if os.environ.get("SPACEDIVE_HOME") and not ({"-h", "--help", "--dry-run", "--text"} & set(sys.argv[1:])):
    from spacedive import setup  # first start: key + permissions, only when something is missing
    from spacedive.single import already_running, remember

    if already_running():
        from spacedive.lang import t

        setup.notify(t("Spacedive läuft schon. ", "Spacedive is already running. ") + setup.ready_text().split(". ", 1)[-1])
        sys.exit(0)
    if not setup.run():  # asks for a missing key, walks through missing permissions (spacedive/setup.py)
        sys.exit(0)
    remember()
    setup.ready()  # "Ready. Hold § (left of 1) or ⌃Space and speak." (spoken and as a notification)

from spacedive.main import main  # noqa: E402

sys.argv[0] = "spacedive"
sys.exit(main())
