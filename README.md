<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/spacedive-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/spacedive-logo-light.png">
    <img src="assets/spacedive-logo-light.png" alt="Spacedive" width="340">
  </picture>
</h1>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2F6BFF" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-0D1534?logo=apple" alt="macOS 14 or later">
  <a href="https://github.com/terencela/spacedive/releases/latest"><img src="https://img.shields.io/github/v/release/terencela/spacedive?label=release&color=6B5CFF" alt="Latest release"></a>
</p>

<p align="center"><b>The open-source alternative to OpenAI Skydive.</b><br>Skydive jumps from 4,000 m. We jump from 39,000.</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/spacedive-hook-dark.gif">
    <source media="(prefers-color-scheme: light)" srcset="assets/spacedive-hook-light.gif">
    <img src="assets/spacedive-hook-light.gif" alt="Hold Control-Space and say “Archive the mail from Lena”. The words fill a black pill at the top of the screen, the Spacedive arrow flies to the Archive button with its comet tail, clicks, and the mail is gone." width="420">
  </picture>
</p>

Spacedive is a voice agent for your Mac. Hold ⌃Space, say what you want, let go: it clicks, types, picks menus and presses shortcuts in any app, with any model you like, or none to start.
It gets the first step ready while you are still talking, and it understands you and answers in your language.

In the works since September 2026, months before OpenAI announced Skydive.

## Everything Skydive does

OpenAI showed Skydive doing seven things. Spacedive does each of them, on any Mac, open source.

| Skydive | Spacedive | How |
|---|---|---|
| Controls your computer | ✓ | Clicks, types, scrolls, drags, picks menus and presses shortcuts in the app in front |
| Understands the screen in real time | ✓ | Reads every button, field and row as text, again after each step; a picture only when an app has few controls |
| Works across apps | ✓ | Any Mac app and any website: "open Notes", "go to LinkedIn and search for …", "remind me tomorrow at 10" |
| Voice and text | ✓ | Hold ⌃Space and talk, or press ⇧⌘Space and type |
| Real-time collaboration | ✓ | [Live mode](#live-mode): talk freely while it watches the window and acts as you go |
| Teaches you software | ✓ | [Guide mode](#modes): ask "how do I …?" and it points, circles and explains, clicking nothing |
| Fast | ✓ | Instant commands skip the model, and it takes the app's own commands before a click ([why](#why-it-feels-fast)) |

## Install

macOS 14 or later, Apple Silicon or Intel.

<p>
  <a href="https://github.com/terencela/spacedive/releases/latest/download/Spacedive.dmg"><img src="https://img.shields.io/badge/Download-Spacedive%20for%20macOS-2F6BFF?style=for-the-badge&logo=apple&logoColor=white" alt="Download Spacedive for macOS (DMG)"></a>
</p>

Or one line in Terminal. It builds the app on your Mac, so there is no Gatekeeper warning, and it needs no sudo:

```sh
curl -fsSL https://raw.githubusercontent.com/terencela/spacedive/main/install.sh | sh
```

From source (needs the Command Line Tools, `xcode-select --install`):

```sh
git clone https://github.com/terencela/spacedive && cd spacedive
SPACEDIVE_SOURCE="$PWD" sh install.sh
```

**First open of the DMG.** The download is not notarized by Apple yet, so macOS stops the first open:

1. Drag Spacedive to Applications and open it. macOS says it cannot check it.
2. Open System Settings › Privacy & Security and click **Open Anyway**.

Once is enough. The Terminal line above skips this step.

Then hold **⌃Space**, say what you want, let go.

**No key? It starts anyway.** Instant commands ("scroll down", "next tab", "open Safari") need no model. Signed in to the Codex CLI with your ChatGPT plan? Spacedive uses that plan, with no key. Add an OpenRouter or Gemini key later in Settings, or run every model on your Mac.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/how-it-works-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/how-it-works-light.png">
    <img src="assets/how-it-works-light.png" alt="How Spacedive works: you say it, it reads the screen as text, it picks the most direct way into the app, it asks before a risky step, it acts, and then it reads the screen again after every step. Press Control-Space or Esc to stop; move the mouse and you take over.">
  </picture>
</p>

```mermaid
flowchart LR
    V[You say it<br/>hold ⌃Space] --> R[Reads the screen<br/>as text]
    R --> W[Picks the way in<br/>app command, menu, shortcut, click]
    W --> G{Risky?<br/>send, delete, pay, post}
    G -->|asks first| Y[Your yes]
    G -->|no| A[Acts]
    Y --> A
    A -->|reads again after every step| R
    U[You: ⌃Space, Esc<br/>or the mouse] -.->|stop or take over| A
```

## Features

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/hero-light.png">
    <img src="assets/hero-light.png" alt="Say it. Your Mac does it. A Mail inbox, the request “Archive the mail from Lena” in the black pill at the top of the screen, and the Spacedive arrow on the Archive button.">
  </picture>
</p>

- **Works in the app in front.** Clicks, typing, menus, shortcuts, scrolling, drag and drop, in any Mac app.
- **Apps and websites by name.** "Open Notes", "go to LinkedIn", and "go to YouTube and search for …" searches inside the site in one step.
- **Notes, Reminders and Calendar.** Lists, reminders and events go straight into the Apple apps.
- **The pill.** Your words appear as you speak, then what it is doing, with a stop button.
- **The arrow.** Spacedive's own pointer flies to each control with a comet tail, so you always see where it acts.
- **Voice or text.** Hold ⌃Space to talk, or press ⇧⌘Space to type. Correct it mid-task: "no, the other one".
- **Instant commands.** Scrolling, tabs, zoom, keys, clicks at the pointer, opening apps: no model, no key, no wait.
- **Your model, or none.** OpenRouter, Gemini, your ChatGPT plan, or every model on your Mac.
- **Asks before risky steps.** Send, delete, pay and post wait for your yes.
- **You can always stop it.** ⌃Space or Esc stops it. Move the mouse and you take over.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/pill-states-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/pill-states-light.png">
    <img src="assets/pill-states-light.png" alt="The pill at the top of the screen in four moments: listening with your words, working with a stop button, asking first with Control-Space for yes, and done.">
  </picture>
</p>

## What you can say

- Go to LinkedIn and search for open source agents
- Open Notes and write a packing list for the trip
- Remind me tomorrow at 10 to call the bank
- Add lunch with Anna to my calendar on Friday at noon
- Reply to Anna: sounds good, see you Friday *(it asks before sending)*
- Archive the mail from Lena
- How do I turn on dark mode? *(it points the way and clicks nothing)*
- Scroll down, next tab, zoom in *(instant, no model)*
- Ouvre Safari et cherche la météo à Lyon
- Busca vuelos a Madrid para el viernes
- Schreib eine Einkaufsliste in Notizen

Speak the way you talk. It understands you and answers in your language.

## Live mode

Live mode keeps one realtime model listening while you talk. You do not hold a key per request: you talk, change your mind halfway through a sentence, and it watches the front window and acts as you go, out loud.

```sh
spacedive live
```

The same rules hold as everywhere else: risky steps ask first, ⌃Space or Esc stops it, and moving the mouse hands control back to you. While Live is on, your voice and the front window stream to the Live model; it stops the moment you end it.

## The macOS app

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/panel-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/panel-light.png">
    <img src="assets/panel-light.png" width="420" alt="The Spacedive menu-bar panel during a task: a timed log of each step, Undo on the typed text, a warning when the screen tried to give orders, and Stop.">
  </picture>
</p>

Spacedive lives in the menu bar. The first launch is a short descent from 39,000 m to the ground: permissions, a model, what it sends, and one practice run.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/app-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/app-light.png">
    <img src="assets/app-light.png" alt="Spacedive onboarding as a descent: at 30,000 m three switches in System Settings that check themselves live, at 4,000 m a practice run where you hold Control-Space and say open Notes, and on the ground, ready.">
  </picture>
</p>

**Talk: hold ⌃Space** from any app, and let go when you are done. Or press ⇧⌘Space and type. Press ⌃Space again while it works to stop it.

**Permissions.** Onboarding opens each page for you and checks every switch the moment it turns on. It never asks twice.

| Permission | Why |
|---|---|
| Accessibility | Click and type for you, read button and field names |
| Input Monitoring | Notice when you hold ⌃Space |
| Microphone | Hear what you ask, only while ⌃Space is held (or Live is on) |
| Screen Recording | Optional: see apps that have few controls to read |

`spacedive doctor --fix` lists anything missing and opens the right page. `spacedive stop` stops it. `spacedive uninstall` removes it.

## Modes

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/modes-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/modes-light.png">
    <img src="assets/modes-light.png" alt="Six ways to run Spacedive. Drive uses your mouse and keys. Background works inside the app while your pointer stays put. Dry run shows where it would click and clicks nothing. Guide points and explains while you click. Live listens while you talk. Local runs every model on your Mac.">
  </picture>
</p>

| Mode | What it does | Your pointer | When you move the mouse |
|---|---|---|---|
| Drive (default) | Uses the real mouse and keyboard, like you would | moves | you take over: it stops and lets go of every key |
| Background | Works inside the app through Accessibility; another app can stay in front | stays put | nothing: keep working |
| Dry run | Plans each step on your real screen and shows where it would act; posts nothing | stays put | it stops |
| Guide | Answers "how do I …?" by pointing, circling and explaining; refuses to click or type | stays put | nothing: you follow along |
| Live | One realtime model listens and acts while you talk | moves in Drive, stays in Background | it stops |
| Local | Every model on your Mac (Ollama or any OpenAI-compatible server on this Mac); nothing leaves it | as the mode you run | as the mode you run |

Pick a mode in Settings › General, or per run: `spacedive --mode background`, `spacedive --dry-run "open Notes"`, `spacedive --local`.

In every mode, **⌃Space or Esc** stops a running task. Steps you cannot undo wait for you: a countdown pill with Cancel and Now. Running out is no; it never goes ahead by itself.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/confirm-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/confirm-light.png">
    <img src="assets/confirm-light.png" alt="A mail to Anna Rossi about to be sent. The Spacedive arrow waits, muted, on the Send button, and a countdown pill under it reads Send to Anna, in 3 s, with Cancel and Now." width="720">
  </picture>
</p>

The arrow shows what Spacedive is doing at a glance:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/companion-states-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/companion-states-light.png">
    <img src="assets/companion-states-light.png" alt="The Spacedive arrow in six states: listening with a ring that moves with your voice, thinking with a light sweep, working as it flies to Send with a comet tail, asking first with a countdown, muted and still after you took over, and done.">
  </picture>
</p>

## Use any model

| Model | What you need |
|---|---|
| Any model on OpenRouter | One OpenRouter key: models from OpenAI, Anthropic, Google and many more |
| Google Gemini | A Gemini key |
| Your ChatGPT plan | No key: sign in to the Codex CLI once (`codex login`), Spacedive uses that sign-in |
| On your Mac | Ollama or any OpenAI-compatible server on this Mac, `spacedive --local`; nothing leaves the Mac |
| None yet | Instant commands work with no model at all |

Keys go into your macOS Keychain and are sent only to their own service. Pick or change the model in Settings › Models.

## Why it feels fast

- **Text, not video.** It reads the names of buttons and fields instead of streaming the screen, so each look is small and quick.
- **The most direct way in.** An app's own command or a menu item does in one step what would take several clicks.
- **Ready when you stop talking.** It prepares the first step while you are still speaking.
- **Instant commands.** Scrolling, tabs, zoom, keys and opening apps never wait for a model.
- **A picture only when it must.** Most apps are read as text; a screenshot is the fallback, not the habit.

## Compared

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/compare-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/compare-light.png">
    <img src="assets/compare-light.png" alt="Spacedive and OpenAI Skydive compared on open source, who can use it, models, how it sees the screen and price. Spacedive: MIT, any Mac on macOS 14 or later, any model, reads the screen as text, free.">
  </picture>
</p>

| | Spacedive | OpenAI Skydive | Closed assistants |
|---|---|---|---|
| Open source | Yes, MIT | No | No |
| Who can use it | Any Mac on macOS 14 or later, anywhere | ChatGPT Pro, not in the EU, UK or Switzerland | An account with the vendor |
| Models | Any: your key, your ChatGPT plan, or local | OpenAI only | Picked by the vendor |
| How it sees | Reads the screen as text | Live video of the screen | Screenshots |
| Price | Free | Pro or Business plan | Monthly plans |

Spacedive is not affiliated with OpenAI. Skydive details from OpenAI's announcement, December 2026.

## Instant commands

These run in about a millisecond with no model and no key, through the same safety rules and mode as everything else.

| Say | Does |
|---|---|
| scroll down, scroll up 3, a bit, a lot | scrolls where your pointer is |
| scroll down a page, half a page, page down | scrolls most of the window |
| next tab, previous tab | switches tabs |
| zoom in, zoom out | zooms |
| press ⌘T, press return | presses the keys |
| click, double click, right click | at your pointer when you let go of ⌃Space |
| type hello | types the text |
| open Safari, open Downloads | opens an app or a folder |
| again, a little more | repeats the last scroll, or half of it |

## You stay in charge

- **⌃Space or Esc stops it.** Any time, in every mode. Held keys and buttons are let go.
- **Move the mouse and you take over.** In Drive, your hand on the mouse ends the task.
- **Asks before what you cannot undo.** Sending, deleting, paying and posting wait for your yes. Silence is no.
- **Some things it never does.** Running scripts fetched from the web, turning off Gatekeeper or SIP, erasing disks, deleting your home folder: refused, never asked.
- **Passwords stay out.** Password field values are blanked before anything reads the screen.
- **Keys stay in your Keychain.** Each key is sent only to its own service. No telemetry.

Report security issues privately: see [SECURITY.md](SECURITY.md).

## FAQ

**Do I need an API key?** No. It starts without one: instant commands work, and your ChatGPT plan works with no key. For everything else, one OpenRouter or Gemini key, or a model on your Mac.

**Which apps does it work in?** Any Mac app and any website. It reads the app's buttons and fields as text, so apps with real controls work best; canvas apps fall back to a picture.

**Does it understand my language?** Speak the way you talk. It understands you and answers in your language.

**Will it take over my mouse?** In Drive, yes, the way you would use it. Background and Guide leave your pointer alone, and Dry run posts nothing.

**Is it Skydive?** No. Spacedive is its own open-source project and is not affiliated with OpenAI.

**Something is not working.** Run `spacedive doctor --fix`. It lists what is missing in plain words and opens the right System Settings page.

## Roadmap

- A download signed and notarized by Apple, so the first open needs no extra step.
- Updates from inside the app.
- More apps read as text, fewer pictures.
- Tested on Intel Macs.

## Contributing

Pull requests are welcome. The tests run offline, with no network and no real input:

```sh
uv run pytest -q
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and the rules that keep it safe to run on people's Macs.

## License

MIT. See [LICENSE](LICENSE). Credits and third-party licenses: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
