# Security

Spacedive can read the front window and click and type on your Mac. Treat it like any tool with those powers.

## Reporting a problem

Please report security problems privately, through a private security advisory on this repository (Security → Report a vulnerability). Do not open a public issue. You will get an answer within 7 days.

Useful to include: the Spacedive version (the Status line of the README you installed), macOS version, what you said or typed, and the relevant lines from `spacedive log`. Remove any keys or personal text first.

## What Spacedive does to keep you safe

- **Asks before what you cannot undo.** Send, delete, submit, pay, buy, publish and sign ask first, in every reply language. No answer within 10 seconds means no. `SPACEDIVE_APPROVE=ask` makes every change ask.
- **You can always stop it.** Moving the mouse more than 80 px stops a task. Esc twice within 0.6 s quits. Control-Option-Esc stops the task.
- **Screen tasks wait for your whole sentence.** Partial transcripts may prepare a step but never click. Only a small fixed set (open an app, website or folder, scroll, volume) can start while you are still talking.
- **Reads, does not stream.** The front window is read as text. A picture of the front window is sent only when the text is not enough or when you ask about the screen. Screenshots are temporary files and are not kept.
- **Keys in the Keychain.** Your API keys are stored in the macOS Keychain. Settings are in a file readable by your user only.
- **Audit log.** Every approved or refused action is written to `runs/audit.jsonl` in the data folder.
- **Local only.** With `spacedive --local`, every request to an address that is not this Mac is refused.
- **No telemetry.** Logs stay in `~/Library/Application Support/Spacedive`.

## What you should know

- Outside local mode, what you say and the text of the front window go to OpenRouter and the model you picked. See "What leaves your Mac" in the README.
- The data folder holds your settings and logs, which can contain text from your screen. Keep it private.
- The browser route can use your signed-in Chrome profile only if you set `SPACEDIVE_CHROME_PROFILE`.
- Apps Spacedive controls still do their own networking: Mail sends mail, Slack talks to Slack.
- Grant Accessibility, Input Monitoring, Microphone and Speech Recognition to Spacedive.app (or, from source, to the terminal you run it from), and to nothing you do not trust.
