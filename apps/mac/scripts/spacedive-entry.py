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
