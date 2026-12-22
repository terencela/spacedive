# Changes

## 0.5.10 (2026-12-22)

### Fixed
- Approve by voice: hold the talk key and say "yes", "let's go" or "continue". Holding the key used to count as a no, whatever you said. "No" declines, anything else is taken as a correction.
- The question waits while you speak, and stays open for 20 seconds instead of 10.
- A yes is not lost when the page moves before the step can run. The same step is not asked twice.
- Opening a post, a notification or a message to read it no longer asks. Sending, posting, paying and deleting still ask every time.
- Commands run while you still hold the key, also in a noisy room. Background sound no longer counts as you still talking.
- Tapping the key a second time runs what you said. It used to throw the words away.
- The live words know the names of your installed apps.
- A command no longer runs twice when you let go of the key at the moment it starts.

## 0.5.9 (2026-12-21)

### Faster
- Questions about the screen ("what do you see?", "read this out") are answered in about a second, in one short sentence. Spacedive reads the screen while you still hold the key and only looks at a small picture when there is little text to read.
- A slow answer from the AI no longer means silence: if it takes too long, Spacedive asks again elsewhere and uses whichever answer comes first.

### New
- Scroll to any spot: "scroll to the middle", "go a third down", "near the end".
- A new voice option with a free monthly allowance: add a Gradium key and replies use it; without one the free Mac voices speak.

## 0.5.8 (2026-12-21)

### Fixed
- The downloaded app now contains all of its code. Downloads of 0.5.x could miss the main code folder and fail to start; installing from Terminal was not affected.

## 0.5.7 (2026-12-21)

### New
- No need to hold the talk key. Tap ⌃Space and speak: Spacedive notices when you have finished (a pause after "and…" or "um" keeps it listening), acts, and listens a few more seconds for a follow-up. Tap again to stop. Holding still works, and now you can give several requests in one hold: each runs as soon as you finish the sentence, the next waits for the one before, and "no, the other one" or "stop" changes the running task right away. Its own voice is never taken as a request.

### Fixed
- When you let go of the talk key, what you said is always used, also when it sounds unfinished ("open the"): Spacedive does what it can with it or asks. A lone "uh" gets a short "Yes?". Shortcuts for set phrases (remember, the camera, "how do I", games, a named field, word counts) now only run when the model agrees; otherwise your words go where the model sends them.

## 0.5.6 (2026-12-21)

### Fixed
- Nothing you say while holding the talk key is dropped any more. "Unlike the first post" was sometimes ignored or answered with a description of the post; now anything that can be read as something to do is done, and only a clear question is answered. When it is unclear, Spacedive looks at the screen and works it out. "Never mind" is said back, and a reply is shown once.

### New
- Spoken rules. Say "whenever I open Slack, mute notifications", "when I say focus, close Twitter and start a 25-minute timer" or "immer wenn ich Mail öffne, …". Spacedive repeats the rule and saves it when you say yes. The rule's task runs like anything you say, so risky steps still ask first. Ask "what rules do I have", "delete the Slack rule", "pause rules", or use `spacedive rules` in Terminal.
- Clap to start a task: "when I clap twice, open Notes". The microphone listens for claps only after you make a clap rule or say "listen for claps", and only if Spacedive already has Microphone access. A dot on the menu-bar icon shows it is listening; "stop listening for claps" turns it off. The sound is checked on your Mac and dropped right away: nothing is recorded, kept or sent. Claps are not listened for while Spacedive speaks, while you hold the talk key, or during a call.

### Steadier
- Simple actions run while you still hold the talk key: say "open Safari" and pause, and Safari opens before you let go (opening apps, folders and websites, switching tabs or apps, scrolling, zoom and volume). Keep talking ("…and go to LinkedIn") and only the rest runs at key up. Anything that types, sends, closes or needs approval still waits for key up.
- One caption while you talk: the live words and the final sentence appear in the same place, never two captions on top of each other, and an old answer no longer stays behind the new words.
- Faster answers: "what do you see on the screen?" goes straight to the screen look, and spoken answers are one short sentence unless you ask for more. The log shows one timing line per turn.
- "Read this aloud" and "copy the answer" also work when you hold the talk key or type in the command box.
- When a task can't go on, Spacedive says what it looked at and what it didn't find, never "blocked".
- Changing one line of a document (a new time, an amount, a typo) rewrites just that line; the rest stays exactly as it was.
- Answers are spoken once, in your ElevenLabs voice, and in the language of the answer: an English answer in a German session gets an English voice. The Mac voice only steps in when ElevenLabs really fails (and the log says why), never with a random system voice.
- The ElevenLabs voice sounds clean again while it streams: no more static, crackle or clicks. Playback waits for a short moment of audio before it starts, pauses smoothly if the connection lags, and fades out when you interrupt it.
- When what you say gives no clear language (a name like "Spotify"), Spacedive answers in English (or the language set in Settings), not in the language of your previous sentence.

## 0.5.5 (2026-12-20)

### New
- `spacedive mcp`: Claude Code, Codex, Cursor and other MCP clients can hand Spacedive a task (`claude mcp add spacedive -- spacedive mcp`). Tools: run a task, a screenshot of the front window, its controls, status and stop. Risky steps still ask on the Mac itself, so the calling agent can never approve them.
- `--app NAME` keeps a task in one app: the app is brought to the front, steps that would switch to another app are refused, and the task stops if the app will not stay in front.
- `--max-seconds N` caps how long a task runs (0 for no limit; 15 minutes by default).
- "Read this aloud" reads the selected text out loud, word for word. It is only read, never carried out.
- "Copy the answer" puts the whole last answer on the clipboard, and the menu-bar card shows a long answer in full.

### Steadier
- A fact you ask Spacedive to remember replaces an older one about the same thing ("I live in Zurich" replaces "I live in Bern").
- Spoken times work without the colon: "ten thirty", "at 10 30", "half past ten", "halb elf".

## 0.5.4 (2026-12-20)

### Safer
- Password fields on web pages are hidden in every picture also when the browser reports the whole page as focused: the page's own focused field is checked, by its kind or its input type.
- Keys go only to the app they are meant for: a key press, a shortcut or typed text is held back when another app has the keyboard, and Spacedive says which app was not in front.
- System prompts (a permission request, the accessibility warning, "downloaded from the internet, open it?", a password sheet) are never answered by Spacedive.
- The keys that lock the screen, log out or force quit apps are never pressed by a task.

### Steadier
- "No, not that one" turns the last pick down for the rest of the task, also in a planned series of steps.
- Chrome, Edge, Brave, Arc and Electron apps (Slack, Notion, VS Code …) are asked to show their content to Accessibility; native apps are left alone, and the setting is turned back off when Spacedive quits.
- Local models on Ollama get a context sized to the prompt and stay loaded between commands (30 minutes); LM Studio and llama.cpp work as before.
- French, Italian, Spanish and Portuguese: every message is translated.

## 0.5.3 (2026-12-20)

### Faster
- A question's answer starts while you still hold the talk key, as soon as you pause, and the spoken reply plays while it downloads.
- The front window is read while you are still talking, so a screen task starts from a finished read.

### Safer
- "Open Fooo and write hello": when the app does not open, the rest is left undone instead of typed into whatever is in front, and Spacedive says so.
- Words that arrive after you pressed Stop (Esc, the menu, the ×, a tap on the talk key) never start anything.
- `spacedive --max-steps N "…"` stops a screen task after N actions.

### Steadier
- Live mode: each step's answer carries a picture of the screen right after that step, so the model judges what the step really did.
- A muted, unplugged or dead microphone is named as such ("only silence"), and `spacedive doctor` lists it.
- A slow voice service gives up within the voice timeout and the next voice speaks the sentence.
- Building the pointer helper with only the Command Line Tools picks an SDK that works.

## 0.5.2 (2026-12-20)

### Safer
- Return in a chat, compose or comment box asks first in any app and on any site: ChatGPT, Claude or WhatsApp in a browser, a reply box on a web page, a desktop chat app. A search field, the address bar and a document's text still take Return without a question.
- In Live mode, typing with Return at the end asks first in a web chat or form.
- Opening a web address or file that downloads or runs an installer or a script (.dmg, .pkg, .command, a workflow …), or a file: or javascript: address, asks first.
- Live mode: after you say no to a step, or stop it, the steps planned behind it don't run.

### Steadier
- One server hiccup (busy, 500, 502, 503 or a timeout) no longer ends the task: Spacedive asks the model again, at most twice, before the next step runs. A step is never done twice.
- "Open Calculator and add 2 and 2" keeps every word: a request is split only where a new command starts.

### Faster
- "Click Downloads" with one control of that name on the screen is clicked at once, without waiting for the model.

## 0.5.1 (2026-12-16)

### Faster
- Questions get one quick answer that starts speaking while it is still being written. A task goes straight on to do the work, and chatter not meant for Spacedive stays silent.
- Speech turns into text about twice as fast when a voice key is set.
- With a key that looks right, Spacedive starts at once. The online key check runs in the background.
- A busy or hung app no longer freezes every screen read.
- Live mode sends screen frames only when something changes, and slows down when nothing happens.

### Understands you better
- Each reply is in the language you just spoke. Accented English is no longer written down as German.
- "My turn", "wait" or grabbing the mouse pauses a task; "go on" picks it up again. "Can you hear me", "be quiet" and "say that again" answer at once. "Um" does nothing, and "can you…" waits for the rest.
- Stop works however you say it ("Stopp, stopp", "please stop", "bitte aufhören", and in many languages), while a sentence that only contains the word stop stays a command.
- Apps open by names said loosely ("text edit", "photobooth"), with a question when two match.
- Requests about the page in front stay on that page; known pages open directly and the browser you are using is used.
- "Under 100,000 km" is a mileage limit, not a price.
- Hands-free listening: a short pause ends a sentence, the mic stays deaf while the reply plays, and a mic on any input channel is heard.
- Talk key: press Change and hold any key or chord (also right ⌥, right ⌘, right ⌃, fn). Spacedive tells you when macOS or another app already uses it, offers a free key in one click, and the new key works without a restart.
- "Show me how" moves on when you take the step, not on a timer, and the ring follows a control that moves.
- Local mode finds LM Studio or llama.cpp when Ollama isn't running, and uses screenshots only with a model that can read images.

### Safer
- Password fields are blacked out in every screen picture before it leaves the Mac. While one can't be hidden, no picture goes out.
- "Don't send it" is honoured: Send, ⌘Return and ⇧⌘D are refused without a question.
- Switches for camera, mic, location, screen recording and firewall in System Settings, and a website's permission sheet, always ask first.
- Typing stops when the app leaves the front or a password prompt takes the keyboard. A field you changed is not written over.
- Clicks re-check the screen: no click after the window moved, the displays changed or something covers the spot. Words inside a video or screen share are never clicked.
- "Always allow" never covers send, pay, delete or terminal steps, and an amount you allowed (Pay 12 CHF) covers only that amount.
- A step whose decision can't be written to the safety log does not run. The log is readable by you only.
- More dangerous terminal commands are refused however they are spelled. Code editors are checked like terminals, and a typed terminal command asks unless it only reads.
- Logs and prompts hide keys and passwords of any shape, also in links and Authorization headers.
- A click found only by pixels asks first when the task sends, pays or deletes.

### Fixed
- The app speaks its replies again after a double-click start. Settings and onboarding save for real.
- A key or model chosen in onboarding is used right away.
- Text is no longer typed twice into Gmail, Slack, Notion and chat boxes that show it a moment late. Emoji stay whole, and new lines no longer send a chat message early.
- Shortcuts hit the right key on Swiss, German and French keyboards.
- Esc hushes the voice, Esc twice stops everything, and Stop also silences speech. A stopped task shows Stopped, not a failure.
- Hold to talk never drops heard words: hiccups are retried, long holds keep going, and a mic change mid-hold recovers or says so.
- Failures are said in plain words (no internet, busy model, key refused, no credits) instead of a silent spinner.
- A task that stops itself says why. An answer that can't be read is asked again instead of ending the task.
- The menu-bar panel, companion and notch bar stay steady on screen and follow displays plugged in or out.
- Spacedive's own clicks reach the app under the notch bar or the companion.
- Live mode keeps going after a dropped connection, clicks controls by name and always lets go of the mouse.
- A refused voice key or unknown voice is told once on screen, then the Mac voice speaks.
- A mistyped number in the settings file no longer stops Spacedive from starting.

### New
- Report a Problem: right-click the menu-bar arrow › Report a Problem…, or run `spacedive report`. It saves the last 100 steps (what was heard, the route, each action and its result, errors) and the version as a zip in Downloads. Keys, card numbers and e-mail addresses are hidden. Nothing is uploaded.

## 0.5.0 (2026-12-16)

First public release.
