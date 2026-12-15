"""Settings written in the user's .env count like real environment variables; the installed app speaks by default."""
import os
import subprocess
import sys

CODE = "import os, spacedive.config; print(os.environ.get('SPACEDIVE_TAKEOVER'), os.environ.get('FEEDBACK'), os.environ.get('PERSONA'))"


def _run(tmp_path, env_text: str, *args: str) -> list[str]:
    (tmp_path / ".env").write_text(env_text)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AUTODO_", "SPACEDIVE_", "SPACEDIVE_")) and k not in ("FEEDBACK", "PERSONA")}
    env["SPACEDIVE_HOME"] = str(tmp_path)
    out = subprocess.run([sys.executable, "-c", CODE, *args], env=env, capture_output=True, text=True, check=True)
    return out.stdout.split()


def test_dotenv_autodo_names_reach_jev_names(tmp_path):
    assert _run(tmp_path, "AUTODO_TAKEOVER=0\n")[0] == "0"


def test_installed_app_speaks_by_default(tmp_path):
    assert _run(tmp_path, "")[1:] == ["voice", "plain"]


def test_voice_off_keeps_chimes(tmp_path):
    assert _run(tmp_path, "AUTODO_VOICE=off\n")[1:] == ["None", "None"]
