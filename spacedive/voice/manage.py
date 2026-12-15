"""`spacedive voice`: which voice Spacedive talks back with, and how to change it.

    spacedive voice                         engines, status, languages, price, speed; who answers in each language
    spacedive voice use kokoro              pick an engine (auto | say | kokoro | piper | openrouter | elevenlabs)
    spacedive voice install kokoro          download Kokoro-82M (354 MB) into the data folder, checksum checked
    spacedive voice install piper [--lang de,fr,it,en,es]   Piper program (60 MB) + one voice per language (63 MB each)
    spacedive voice remove kokoro|piper     delete the downloaded files
    spacedive voice test "Hallo" --lang de [--engine piper] [--out reply.wav]   speak it (or only write the file)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from spacedive import config
from spacedive.voice import tts

# Kokoro release files (github.com/thewh1teagle/kokoro-onnx, release model-files-v1.0). The release publishes no
# checksums; these SHA-256 were taken from the files downloaded on 14 Dec 2026 and pin them from now on.
KOKORO_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = {
    tts.KOKORO_MODEL: (325_532_387, "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"),
    tts.KOKORO_VOICES_FILE: (28_214_398, "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"),
}

# Piper voices (huggingface.co/rhasspy/piper-voices). The SHA-256 is the one Hugging Face publishes for each file.
PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
PIPER_VERSION = "piper-tts==1.9.1"
PIPER_FILES = {
    "de_DE-thorsten-medium": ("de/de_DE/thorsten/medium", 63_221_984, "fd270eb3d1ebf91d763f8a0f949b1b1bebdfefaea18c3aaf8577dd34536e064f"),
    "fr_FR-siwis-medium": ("fr/fr_FR/siwis/medium", 63_221_984, "b1d946fd68d0347155fa59bce0a018924abbef3c1561181db45ca463d83963ef"),
    "it_IT-paola-medium": ("it/it_IT/paola/medium", 63_221_984, "f9b8658aa8c01f8280aa88488f6e7643a639b6225a81514c40440a01f6364a20"),
    "en_GB-alan-medium": ("en/en_GB/alan/medium", 63_221_984, "149984ff0aedb53d9d5a0051f5ce5d0532bca5237d7a8f16ec624d4d98904dd1"),
    "es_ES-davefx-medium": ("es/es_ES/davefx/medium", 63_221_984, "d2c9224e122321aac3c33343957fff4d0f465226cb74c66b0f520ca3f8c0dd07"),
}

LANG_NAMES = {"en": "English", "de": "German", "fr": "French", "it": "Italian", "es": "Spanish"}


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.0f} MB"


# ------------------------------------------------------------------ download


class ChecksumError(RuntimeError):
    pass


def download(url: str, dest: Path, size: int | None = None, sha256: str | None = None, client: httpx.Client | None = None,
             label: str | None = None) -> Path:
    """Stream `url` to `dest` (via a .part file), show progress, check size and SHA-256. Skips a file already good."""
    if dest.exists() and sha256 and _sha256(dest) == sha256:
        print(f"  {dest.name}: already there, checksum ok")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=True)
    h = hashlib.sha256()
    got = 0
    last = 0.0
    try:
        with client.stream("GET", url) as r:
            r.raise_for_status()
            total = size or int(r.headers.get("content-length") or 0)
            with part.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
                    now = time.monotonic()
                    if total and (now - last > 0.5 or got == total):
                        last = now
                        print(f"\r  {label or dest.name}: {_mb(got)} of {_mb(total)}", end="", flush=True)
        print()
        if size and got != size:
            raise ChecksumError(f"{dest.name}: got {got} bytes, expected {size}")
        if sha256 and h.hexdigest() != sha256:
            raise ChecksumError(f"{dest.name}: checksum does not match (download damaged or file changed upstream)")
        part.replace(dest)
        return dest
    finally:
        part.unlink(missing_ok=True)
        if own:
            client.close()


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ install


def install_kokoro(client: httpx.Client | None = None, folder: Path | None = None) -> int:
    folder = folder or tts.KOKORO_DIR
    try:
        import kokoro_onnx  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError:
        print("The Kokoro Python parts are missing. Run in the Spacedive folder: uv sync")
        return 1
    total = sum(s for s, _ in KOKORO_FILES.values())
    print(f"Kokoro-82M (Apache-2.0): {_mb(total)} into {folder}")
    for name, (size, sha) in KOKORO_FILES.items():
        download(KOKORO_BASE + name, folder / name, size, sha, client)
    print("Kokoro is ready. It speaks English, French, Italian, Spanish, Portuguese and Hindi; German stays with say or Piper.")
    print("Use it: spacedive voice use kokoro   (auto already picks it)")
    return 0


def _uv() -> str | None:
    return shutil.which("uv") or next((str(p) for p in (Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv") if p.exists()), None)


def install_piper(langs: list[str], client: httpx.Client | None = None, folder: Path | None = None, tools: Path | None = None,
                  run=subprocess.run) -> int:
    folder = folder or tts.PIPER_DIR
    tools = tools or tts.PIPER_TOOLS
    names = []
    for lang in langs:
        name = tts.PIPER_BY_LANG.get(lang)
        if not name or name not in PIPER_FILES:
            print(f"No Piper voice set up for '{lang}'. Known: {', '.join(sorted(tts.PIPER_BY_LANG))}")
            return 1
        names.append(name)
    size = sum(PIPER_FILES[n][1] for n in names)
    print(f"Piper (program GPL-3.0, voices MIT/CC0): about 60 MB program + {_mb(size)} voices into {folder}")
    if not (tts.piper_bin()):
        uv = _uv()
        if not uv:
            print("uv is missing (it comes with install.sh). Install it from https://docs.astral.sh/uv/ and run this again.")
            return 1
        env = {**os.environ, "UV_TOOL_DIR": str(tools / "uv"), "UV_TOOL_BIN_DIR": str(tools / "bin")}
        print(f"  installing {PIPER_VERSION} as its own program (kept apart from Spacedive)")
        r = run([uv, "tool", "install", "--force", PIPER_VERSION], env=env, capture_output=True, text=True)
        if r.returncode:
            print("  piper install failed:\n" + (r.stderr or "")[-600:])
            return 1
    for n in names:
        path, size, sha = PIPER_FILES[n]
        download(f"{PIPER_BASE}{path}/{n}.onnx", folder / f"{n}.onnx", size, sha, client)
        download(f"{PIPER_BASE}{path}/{n}.onnx.json", folder / f"{n}.onnx.json", None, None, client)
    print("Piper is ready for: " + ", ".join(LANG_NAMES.get(x, x) for x in langs) + ". Use it: spacedive voice use piper")
    return 0


def remove(engine: str) -> int:
    if engine == "kokoro":
        for name in KOKORO_FILES:
            (tts.KOKORO_DIR / name).unlink(missing_ok=True)
        print(f"Removed Kokoro files from {tts.KOKORO_DIR}")
        return 0
    if engine == "piper":
        shutil.rmtree(tts.PIPER_DIR, ignore_errors=True)
        shutil.rmtree(tts.PIPER_TOOLS / "uv", ignore_errors=True)
        (tts.PIPER_TOOLS / "bin" / "piper").unlink(missing_ok=True)
        print(f"Removed Piper from {tts.PIPER_DIR} and {tts.PIPER_TOOLS}")
        return 0
    print("Only kokoro and piper are downloaded; nothing to remove for " + engine)
    return 1


# ------------------------------------------------------------------ choose


def env_file() -> Path:
    return config.DATA / ".env"


def use(engine: str) -> int:
    engine = engine.lower()
    if engine not in tts.ENGINES and engine != "auto":
        print(f"Unknown voice engine '{engine}'. Pick one of: auto, {', '.join(tts.ENGINES)}")
        return 1
    ok, why = tts.available(engine) if engine != "auto" else (True, "")
    p = env_file()
    lines = p.read_text().splitlines() if p.exists() else []
    lines = [ln for ln in lines if not re.match(r"\s*(SPACEDIVE_TTS|TTS_ENGINE)\s*=", ln)]
    lines.append(f"SPACEDIVE_TTS={engine}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    os.environ["SPACEDIVE_TTS"] = engine
    print(f"Voice set to {engine} in {p}. Restart Spacedive to hear it (spacedive stop, then spacedive).")
    if not ok:
        print(f"Note: {engine} is {why}. Until then replies use say.")
    return 0


# ------------------------------------------------------------------ show


def rows() -> list[dict]:
    out = []
    for e in tts.ENGINES:
        ok, why = tts.available(e)
        out.append({"engine": e, "ready": ok, "status": why, **tts.ENGINE_INFO[e]})
    return out


def show(as_json: bool = False) -> int:
    conf = tts.configured()
    engines = tts.chain()
    per_lang = {lang: tts.pick(lang, engines) for lang in ("en", "de", "fr", "it", "es")}
    if as_json:
        print(json.dumps({"configured": conf, "chain": engines, "per_language": per_lang, "local": tts._local(), "engines": rows()}, indent=1))
        return 0
    print(f"Spacedive talks back with: {engines[0]}   (setting: {conf}{', local mode' if tts._local() else ''})")
    print("By language: " + ", ".join(f"{LANG_NAMES[k]} {v}" for k, v in per_lang.items()))
    print()
    for r in rows():
        mark = "ready" if r["ready"] else "-"
        print(f"  {r['engine']:<11} {mark:<6} {r['where']}")
        print(f"  {'':<11}        {r['price']}; {r['languages']}; {r['latency']}; size {r['size']}")
        if not r["ready"]:
            print(f"  {'':<11}        {r['status']}")
    print()
    print("Change it: spacedive voice use <engine>   Try it: spacedive voice test \"Hallo, ich bin bereit.\" --lang de")
    return 0


def test(argv: list[str]) -> int:
    text, lang, engine, out = None, None, None, None
    it = iter(argv)
    for a in it:
        if a == "--lang":
            lang = next(it, None)
        elif a == "--engine":
            engine = next(it, None)
        elif a == "--out":
            out = next(it, None)
        elif text is None:
            text = a
    text = text or "Hello, I am ready."
    code = tts.language_of(text, lang)
    sp = tts.Speaker(enabled=False, engine=engine)  # enabled=False: no warm-up threads in a one-shot command
    used, path, secs = tts.timed_render(sp, text, code)
    voice = sp.voice_for(used, code)
    print(f"{used} ({voice}), {LANG_NAMES.get(code, code)}: audio ready in {secs * 1000:.0f} ms")
    if out:
        if path is None:
            print("No file made.")
            return 1
        shutil.copyfile(path, out)
        print(f"Wrote {out}")
        return 0
    if path is not None:
        subprocess.run(["afplay", str(path)])
    else:
        subprocess.run(["say", "-v", voice, "-r", str(sp.rate), text])
    return 0


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("list", [])
    if cmd in ("list", "--json", "status"):
        return show("--json" in argv)
    if cmd == "use" and rest:
        return use(rest[0])
    if cmd == "install" and rest:
        if tts._local():
            print("Local mode blocks downloads. Install once without it (no SPACEDIVE_LOCAL, no --local), then go local again.")
            return 1
        try:
            if rest[0] == "kokoro":
                return install_kokoro()
            if rest[0] == "piper":
                langs = ["de"]
                if "--lang" in rest and rest.index("--lang") + 1 < len(rest):
                    langs = [x.strip() for x in rest[rest.index("--lang") + 1].split(",") if x.strip()]
                return install_piper(langs)
        except (httpx.HTTPError, ChecksumError, OSError) as e:
            print(f"\nDownload failed: {e}. Nothing half-finished was kept; run the same command again.")
            return 1
        print("Installable voices: kokoro, piper")
        return 1
    if cmd == "remove" and rest:
        return remove(rest[0])
    if cmd in ("test", "say"):
        return test(rest)
    print(__doc__)
    return 0 if cmd in ("-h", "--help", "help") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
