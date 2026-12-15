# Contributing

Thanks for helping. Spacedive clicks and types on people's Macs, so a few rules matter more than usual.

## Setup

Needs macOS 14 or later and [uv](https://docs.astral.sh/uv/). The buddy pointer needs the Xcode command line tools (`xcode-select --install`); Xcode itself is not needed.

```sh
git clone https://github.com/terencela/spacedive && cd spacedive
uv sync
uv run pytest -q                                   # the whole suite, offline
uv run ruff check .                                # lint
uv run spacedive --text "open Safari" --dry-run    # plan one command, touch nothing
```

From source, macOS gives the permissions (Accessibility, Input Monitoring, Microphone, Speech Recognition) to your terminal app. `spacedive doctor` says which one is missing.

## Rules

1. **Tests stay offline.** No network, no real clicks, no microphone. Use the stand-ins the existing tests use for macOS, the models and the speaker. A test that needs a real Mac (screen, microphone, permissions) must skip itself when they are not there.
2. **Every change to the outside world goes through the approval broker** (`spacedive/broker/`). Send, delete, submit, pay, buy, publish and sign must ask first, in every language the replies use. Do not add a route that writes without it.
3. **Screen tasks wait for the final transcript.** Partial transcripts may prepare a step (read the screen, route, ask the model) but never click. Only the closed set in `EARLY_ACTIONS` (`spacedive/voice/partials.py`: open an app, website or folder, scroll, volume and the like) may start early; nothing that asks the broker belongs there.
4. **The user can always stop it.** Moving the mouse stops a task, Esc twice quits. New long-running work must check for both.
5. **Local only means local.** With `SPACEDIVE_LOCAL=1`, every request to an address that is not this Mac is refused (`spacedive/local.py`). New network calls must go through the same check.
6. **No keys in code, tests, fixtures, logs or git history.** Keys live in the macOS Keychain. Logs name a key, never its value.
7. **No telemetry or analytics.** Logs stay in the data folder on the Mac.
8. **Say why a dependency is needed** when you add one, and keep it to libraries with an open-source license.

## Where things live

| Folder | What |
|---|---|
| `spacedive/voice/` | Talk key, speech recognition, partial transcripts, spoken replies |
| `spacedive/see/` | Accessibility tree, on-device text reading, screenshots |
| `spacedive/routes/` | Ways into apps: AppleScript, Shortcuts, Apple apps, browser |
| `spacedive/brain/` | Decision model, second look, memory, prompts |
| `spacedive/act/` | Mouse, keyboard, drag and drop, Accessibility actions |
| `spacedive/broker/` | Approvals and the audit log |
| `spacedive/fast/` | Instant keys, no model |
| `apps/mac/buddy/` | The Swift pointer, pill and Settings window |
| `apps/mac/app/` | App bundle and dmg build |

## Adding instant key words

Add the phrase to `spacedive/fast/words.py`, written the way `normalize()` leaves it: lower case, no accents, single spaces. Add a case to the instant-key tests in every language you touch.

## README images

The images in `assets/` are HTML pages in `assets/src/`, rendered with headless Chrome: `sh assets/src/render.sh` (all) or `sh assets/src/render.sh hero` (one). Edit the HTML, render, and commit both.

## Pull requests

Keep a change to one thing, say what it changes for the person using Spacedive, and run `uv run pytest -q` and `uv run ruff check .` before you send it. If it changes what is sent off the Mac, update "What leaves your Mac" in the README in the same pull request.
