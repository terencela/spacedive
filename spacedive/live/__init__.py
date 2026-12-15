"""Live mode: one realtime model hears the mic, watches the front window and acts, in one loop.

Instead of speech-to-text → router → decision model → actions → text-to-speech, a single realtime session
(Gemini Live by default, OpenAI Realtime as the alternative) gets:
- the microphone as a 16 kHz PCM stream,
- the frontmost window as JPEG frames (about 1 per second, only when the picture changed),
and answers with streamed speech plus tool calls that run on Spacedive's own action layer
(click, type, key, drag, scroll, open_app, run_script, read_screen_elements). The approval broker still asks
before sending, deleting and other risky steps.

Start: `spacedive live` (or SPACEDIVE_MODE=live spacedive). Key: GEMINI_API_KEY / OPENAI_API_KEY, or the Keychain
(service "spacedive", account "gemini" / "openai"). Modules:
- keys.py      which provider, which key, the message when none is set
- protocol.py  Gemini Live and OpenAI Realtime messages ↔ one small event model
- tools.py     tool declarations and the ToolBox that checks, approves and runs them
- hands.py     the real Mac hands (AX, Quartz events, AppleScript)
- media.py     frame grabbing and JPEG encoding, mic source, speaker player, test fakes
- session.py   the websocket loop: send audio and frames, play audio, run tools, barge-in, resume
- run.py       the `spacedive live` command
"""
