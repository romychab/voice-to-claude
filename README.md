# voice-to-claude

Speak to Claude Code in Ukrainian; get a clean English prompt.

```
Hotkey → Handy records → Parakeet V3 (on your machine) → Ukrainian text
       → voice-to-claude (this repo, on 127.0.0.1) → claude -p (Haiku, your subscription)
       → clean English → Handy pastes it into Claude Code → you review and press Enter
```

[Handy](https://handy.computer) does the recording, speech-to-text and pasting.
This repo adds the missing middle step: a tiny local service that Handy calls as a
"custom OpenAI-compatible provider", which hands your transcript to Claude Code
(`claude -p`) with the instructions in [`prompt.md`](prompt.md): drop filler and
false starts, keep every technical detail, translate to concise English.

It uses your **Claude subscription** through the Claude Code CLI. No API key, no
extra billing. The text is pasted, **not sent**: you always review it first.

## Requirements

- Linux (tested on KDE/X11) or macOS
- [Claude Code](https://code.claude.com) installed and logged in with your subscription (`claude` on your PATH)
- Python 3.8+ (macOS: if `python3` is missing, run `xcode-select --install`)
- [Handy](https://handy.computer)

No root/sudo needed: everything is installed for your user only.

## 1. Install the service

Put this folder on each machine (for example `~/IdeaProjects/voice-to-claude`; clone it
from wherever you keep the repo, or copy it), then:

```bash
cd ~/IdeaProjects/voice-to-claude
./install.sh
```

`install.sh`:
- checks Python, finds `claude` and asks it one tiny question to confirm it is logged in
- installs a per-user background service that starts automatically at login:
  - Linux: `~/.config/systemd/user/voice-to-claude.service` (`systemctl --user`)
  - macOS: `~/Library/LaunchAgents/dev.voice-to-claude.plist` (`launchctl`)
- runs `./status.sh`, which ends with a live test: a Ukrainian sample goes in and English comes out

Re-run `./install.sh` after `git pull` or after moving this folder.

## 2. Configure Handy

Labels below are Handy's own English UI labels (taken from Handy's source, October 2026).

1. **Turn post-processing on.** It is off by default. In Handy's settings, open
   **Debug** and enable **Post Processing** ("Enable AI-powered text refinement after
   transcription"). A **Post Process** page then appears in the sidebar.

   On Linux, running `handy --toggle-post-process` once also made it appear. That
   command really starts a post-processing recording in the running Handy (run it again
   to stop). It is handy later too: you can bind it to a desktop shortcut.
2. **Speech model:** **Parakeet V3**. It detects Ukrainian by itself.
   In **Advanced**, leave **Translate to English** **off**: the LLM step translates better.
3. **Post Process → API (OpenAI Compatible):**

   | Field | Value |
   |---|---|
   | Provider | **Custom** |
   | Base URL | `http://127.0.0.1:8787/v1` |
   | API Key | leave empty (if Handy insists, type `none`; it is ignored) |
   | Model | `claude-haiku` (use **Refresh models**, or type it) |

4. **Post Process → Prompt:** **Create New Prompt**. Give it a **Prompt Label** such as
   `voice-to-claude`, set **Prompt Instructions** to exactly `${output}`, then **Create Prompt**
   and choose it as the **Selected Prompt**. The real instructions live in `prompt.md`.
5. **Shortcuts** (General → Handy Shortcuts): Handy runs post-processing only for
   recordings started with the **Post-Processing Hotkey**. Give that hotkey
   **Ctrl+Space**, and move the **Transcribe Shortcut** to another key (it still gives plain
   Ukrainian text, which is occasionally useful).
6. **Advanced:** set **Paste Method** to **Clipboard (Ctrl+Shift+V)** (terminal-safe)
   and keep **Auto Submit** **Off**.

## 3. Use it

Focus your Claude Code terminal, press **Ctrl+Space**, speak, press **Ctrl+Space**
again. After about 2–3 seconds the English version appears in the prompt. Edit it if
needed, press Enter.

If the **raw Ukrainian** appears instead, the service fell back on purpose
(nothing you said is lost). See Troubleshooting.

## Everyday commands

| Command | What it does |
|---|---|
| `./status.sh` | Service state, recent problems, one live test |
| `./status.sh --samples` | Live test with every file in `samples/`, useful after editing `prompt.md` |
| `./collect-logs.sh` | Writes `voice-to-claude-diagnostics-<time>.txt` to send for investigation (`--all` for full logs) |
| `./install.sh` | Install or update the service |
| `./uninstall.sh` | Remove the service, keep logs (`--purge` deletes logs too) |

## Customising

- **The instructions:** edit [`prompt.md`](prompt.md). Changes apply to the next dictation, with no restart.
- **Settings:** set them when running `./install.sh`; they are remembered for the service and the scripts:

  | Variable | Default | Meaning |
  |---|---|---|
  | `VTC_PORT` | `8787` | Port (if you change it, update Handy's Base URL too) |
  | `VTC_MODEL` | `haiku` | Model passed to `claude --model` |
  | `VTC_TIMEOUT` | `30` | Seconds before giving up and pasting the raw transcript |
  | `VTC_LOG_LEVEL` | `debug` | `debug` logs full text; `info` logs only lengths |

  Example: `VTC_TIMEOUT=45 ./install.sh`

## Logs and reporting problems

- Log file: Linux `~/.local/state/voice-to-claude/server.log`, macOS `~/Library/Logs/voice-to-claude/server.log`.
  JSON Lines, one event per line, rotated at 5 MB (3 old copies kept).
- Each dictation is one `completion` event: what Handy sent, the transcript, the exact
  `claude` command (prompt shown as a hash), its exit code, stdout/stderr, the timing,
  the outcome (`ok`, `empty_input`, `bad_request`, `fallback_<reason>`) and what was pasted.
  Its `request_id` matches the response Handy received.
- **Something wrong?** Run `./collect-logs.sh` and send the file it writes. It contains
  what you dictated, so look through it first.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Raw Ukrainian pasted | Handy falls back to your raw text whenever post-processing fails, silently. Run `./status.sh`: if the server is **NOT answering** (for example after moving this folder), run `./install.sh`. Otherwise the log names the reason: `fallback_error` often means Claude Code is logged out (run `claude`, log in); `fallback_timeout` means a slow response (raise it: `VTC_TIMEOUT=45 ./install.sh`). |
| Plain Ukrainian although the service works | You used the Transcribe Shortcut instead of the Post-Processing Hotkey. Check step 2.5. |
| Slow | A dictation normally takes about 2–3 s (Claude Code startup plus a short Haiku reply). Much slower means extended thinking is back on or the API is slow; check `duration_ms` and the `claude` argv in the log. |
| Port already in use | Another program uses 8787: `VTC_PORT=8788 ./install.sh`, then update Handy's Base URL. |
| macOS: the first request fails or hangs | macOS may ask whether the background service may use the "Claude Code" keychain item. Allow it, then `./status.sh`. |

## Privacy

- Audio never leaves your computer (Parakeet runs locally).
- The transcript goes to Anthropic through your own `claude` CLI, exactly like a typed prompt.
- The service listens only on `127.0.0.1`. Don't expose the port or share it: it is for your personal dictation.
- Logs stay in your home folder and contain your dictation at the default `debug` level.

## Development

```bash
python3 -m unittest discover -s tests -v   # fast tests; a fake claude stands in for the real one
tests/docker/run.sh                        # install/uninstall/status/collect-logs in Ubuntu + systemd (Docker)
```

The design spec and implementation plan are in [`docs/superpowers/`](docs/superpowers/).
