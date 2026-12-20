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

<p align="center"><b>Say the task. Your Mac does it.</b><br>Skydive jumps from 4,000 m. We jump from 39,000, the edge of space.</p>

<p align="center">
  <img src="assets/spacedive-demo.gif" alt="One minute of Spacedive at real speed: it checks the weather in Lucerne, writes a packing list, does math in Calculator, opens LinkedIn, answers a question out loud, clears an inbox, finds a train and texts Lena the platform." width="720">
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
| Fast | ✓ | Instant commands skip the model, and it takes the app's own commands before a click ([why](#speed)) |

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

## From voice to click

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

## What it can do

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
- **Rules you say once.** "Whenever I open Slack, mute notifications" or "when I say focus, close Twitter": it repeats the rule and keeps it after your yes.
- **Clap to start.** "When I clap twice, open Notes." It listens for claps only after you ask, on your Mac, and records nothing.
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

Start Live once and just keep talking. No key to hold for each request: change your mind mid-sentence, add a step, and it follows the front window and acts while you speak, answering out loud.

```sh
spacedive live
```

Nothing gets looser in Live: risky steps still pause for your OK, ⌃Space or Esc ends it, and touching the mouse puts you back in control. Your voice and the front window go to the model only while Live runs.

## Use it from other agents

`spacedive mcp` lets Claude Code, Codex, Cursor or any MCP client hand a task to Spacedive on your Mac.

```sh
claude mcp add spacedive -- spacedive mcp
```

Other clients take the same command: `{"mcpServers": {"spacedive": {"command": "spacedive", "args": ["mcp"]}}}`.

Tools: `run_task` (a goal; `app` keeps every step in one app; `max_steps`, `max_seconds`), `screenshot`, `controls`, `status` and `stop`. Risky steps still pause for your OK on the Mac itself, so the other agent can never approve them. The app that runs the agent needs Accessibility and Screen Recording.

## In the menu bar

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

**Talk: tap ⌃Space** from any app and speak; it notices when you are done and acts, then listens a few seconds for a follow-up. Tap again to stop listening. Or hold ⌃Space and give one request after another: each runs as soon as you finish the sentence, and the next waits its turn. Or press ⇧⌘Space and type. Press ⌃Space while it works to stop it.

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
    <img src="assets/modes-light.png" alt="Six ways to run Spacedive: with your pointer, without it, as a rehearsal, as a guide, live while you talk, or fully on your Mac.">
  </picture>
</p>

| | How it works | Your mouse |
|---|---|---|
| **Hands on** (default) | Moves the pointer and types, the way a person at your desk would | Grab it and the task stops, every held key released |
| **Hands off** | Talks to the app's own controls, so another window can stay in front | Yours the whole time |
| **Rehearse** | Marks every spot it would touch on your real screen, then changes nothing | Moving it ends the rehearsal |
| **Guide** | You ask "how do I …?", it circles the right control and explains; you do the clicking | Yours |
| **Live** | Keeps listening and acts while you talk | Like Hands on or Hands off, whichever is set |
| **Local** | Any of the above with a model on your own Mac (Ollama or a compatible server), so nothing goes out | Same as the mode you run |

Pick a mode in Settings › General, or per run: `spacedive --mode background`, `spacedive --dry-run "open Notes"`, `spacedive --local`.

Keep a task in one app with `--app Notes`, and cap its time with `--max-seconds 120`.

**⌃Space or Esc** ends a task in any mode. Before anything permanent, like sending or deleting, it pauses for review: Cancel, or Now to go ahead. If you don't answer, the answer is no.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/confirm-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/confirm-light.png">
    <img src="assets/confirm-light.png" alt="A mail to Anna Rossi about to be sent. The Spacedive arrow waits, muted, on the Send button, and a countdown pill under it reads Send to Anna, in 3 s, with Cancel and Now." width="720">
  </picture>
</p>

Watch the arrow and you know where it is:

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/companion-states-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/companion-states-light.png">
    <img src="assets/companion-states-light.png" alt="The Spacedive arrow in six states: listening with a ring that moves with your voice, thinking with a light sweep, working as it flies to Send with a comet tail, asking first with a countdown, muted and still after you took over, and done.">
  </picture>
</p>

## Your model, your choice

| Model | What you need |
|---|---|
| Any model on OpenRouter | One OpenRouter key: models from OpenAI, Anthropic, Google and many more |
| Google Gemini | A Gemini key |
| Your ChatGPT plan | No key: sign in to the Codex CLI once (`codex login`), Spacedive uses that sign-in |
| On your Mac | Ollama or any OpenAI-compatible server on this Mac, `spacedive --local`; nothing leaves the Mac |
| None yet | Instant commands work with no model at all |

Keys go into your macOS Keychain and are sent only to their own service. Pick or change the model in Settings › Models.

## Speed

- **Text, not video.** It reads the names of buttons and fields instead of streaming the screen, so each look is small and quick.
- **The most direct way in.** An app's own command or a menu item does in one step what would take several clicks.
- **Ready when you stop talking.** It prepares the first step while you are still speaking.
- **Instant commands.** Scrolling, tabs, zoom, keys and opening apps never wait for a model.
- **A picture only when it must.** Most apps are read as text; a screenshot is the fallback, not the habit.

## Next to the others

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

Short, common commands skip the model entirely. They feel instant, cost nothing, and still pass the same checks as everything else.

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
| again, more, less | repeats the last scroll, bigger or smaller |

## You stay in charge

- **⌃Space or Esc ends it.** At any moment. Nothing stays pressed afterwards.
- **Move the mouse and you take over.** Your hand wins, always.
- **Pauses for review before anything permanent.** Sending a message, deleting files, paying, posting: your call. No answer means no.
- **Some things it never does.** Running scripts fetched from the web, turning off Gatekeeper or SIP, erasing disks, deleting your home folder: refused, never asked.
- **Password fields are never read.** Their contents are blanked before the model sees the screen.
- **Keys stay in your Keychain.** Each key is sent only to its own service. No telemetry.

Report security issues privately: see [SECURITY.md](SECURITY.md).

## FAQ

**Do I need a key?** Not to start: instant commands work, and your ChatGPT plan works with no key. For everything else, one OpenRouter or Gemini key, or a model on your Mac.

**Which apps does it work in?** Any Mac app and any website. It reads the app's buttons and fields as text, so apps with real controls work best; canvas apps fall back to a picture.

**Does it understand my language?** Speak the way you talk. It understands you and answers in your language.

**Does it use my mouse?** In Hands on, yes. Hands off and Guide leave it to you, and Rehearse changes nothing.

**Is it Skydive?** No. Spacedive is its own open-source project and is not affiliated with OpenAI.

**Something's off.** `spacedive doctor --fix` tells you what's missing and takes you straight to the setting that fixes it. Still stuck? Right-click the menu-bar arrow › Report a Problem… (or `spacedive report`): it saves the last 100 steps and the version as a zip in Downloads, keys and personal numbers hidden. Nothing is sent; attach it to an issue if you like.

## Roadmap

- A download signed and notarized by Apple, so the first open needs no extra step.
- Updates from inside the app.
- More apps read as text, fewer pictures.
- Tested on Intel Macs.

## Contributing

Pull requests welcome. The test suite never touches the network or your real mouse and keyboard:

```sh
uv run pytest -q
```

Setup and house rules are in [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE). Credits and third-party licenses: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
