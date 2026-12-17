# voice-to-claude

Speak to Claude Code in Ukrainian; get a clean English prompt.

```
Hotkey → Handy records → Parakeet V3 (on your machine) → Ukrainian text
       → voice-to-claude (this repo, on 127.0.0.1) → Claude API (Haiku 5.5, your API key)
       → clean English → Handy pastes it into Claude Code → you review and press Enter
```

[Handy](https://handy.computer) does the recording, speech-to-text and pasting.
This repo adds the missing middle step: a tiny local service that Handy calls as a
"custom OpenAI-compatible provider", which sends your transcript to the
Claude API with the instructions in [`prompt.md`](prompt.md): drop filler and
false starts, keep every technical detail, translate to concise English.

It uses your own **Anthropic API key** and API credit. A dictation costs about
**$0.0001** (Haiku 5.5, $0.10 / $0.50 per million input / output tokens). You don't
need Claude Code. The text is pasted, **not sent**: you always review it first.

## Requirements

- Linux (tested on KDE/X11) or macOS
- Python 3.10+ (macOS: `brew install python`; Ubuntu: `sudo apt install python3 python3-venv`)
- An [Anthropic Console](https://console.anthropic.com) account with some credit, and an API key (Console, API keys)
- [Handy](https://handy.computer)

No root/sudo needed to run it: everything is installed for your user only.

## 1. Install the service

Clone the repo on each machine where you dictate, then run the installer from it:

```bash
git clone https://github.com/romychab/voice-to-claude.git
cd voice-to-claude
./install.sh
```

`install.sh`:
- checks Python and builds a private environment (`venv`) in the state folder (Linux `~/.local/state/voice-to-claude`, macOS `~/Library/Application Support/voice-to-claude`) with the pinned `anthropic` package
- gets your API key: it asks for it (typing is hidden) or, without a terminal, takes `ANTHROPIC_API_KEY` from the environment. The key is stored in `api-key` in the state folder, mode 600, and checked with one tiny API request. A key the API rejects (auth error) never replaces the stored one; if the check fails for another reason (network, credit), the new key is still saved
- installs a per-user background service that starts automatically at login:
  - Linux: `~/.config/systemd/user/voice-to-claude.service` (`systemctl --user`)
  - macOS: `~/Library/LaunchAgents/dev.voice-to-claude.plist` (`launchctl`)
- runs `./status.sh`, which ends with a live test: a Ukrainian sample goes in and English comes out

Re-run `./install.sh` after `git pull` or after moving this folder. The previous service
keeps running unchanged until `./install.sh` succeeds (key and API check included) **or the
service restarts** (for example after a reboot), so finish `./install.sh` soon after `git pull`.

To replace the key later (revoked, rotated), run `./install.sh --set-key`. The service
reads the key file on every request, so no restart is needed.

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
again. After about a second the English version appears in the prompt. Edit it if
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
| `./install.sh --set-key` | Replace the stored API key (a key the API rejects is not kept; other check failures still save it) |
| `./uninstall.sh` | Remove the service, keep logs and the key (`--purge` deletes logs, the API key and the Python environment, also a key file set through `VTC_API_KEY_FILE` outside the state folder) |

## Customising

- **The instructions:** edit [`prompt.md`](prompt.md). Changes apply to the next dictation, with no restart.
- **Settings:** set them when running `./install.sh`; they are remembered for the service and the scripts:

  | Variable | Default | Meaning |
  |---|---|---|
  | `VTC_PORT` | `8787` | Port (if you change it, update Handy's Base URL too) |
  | `VTC_MODEL` | `claude-haiku-5-5` | Anthropic model name. It must accept thinking turned off (the service always sends it); the default `claude-haiku-5-5` does |
  | `VTC_API_KEY_FILE` | `<state folder>/api-key` | File holding the API key |
  | `VTC_TIMEOUT` | `30` | Seconds before giving up and pasting the raw transcript |
  | `VTC_LOG_LEVEL` | `debug` | `debug` logs full text; `info` logs only lengths |

  Example: `VTC_TIMEOUT=45 ./install.sh`

## Logs and reporting problems

- Log file: Linux `~/.local/state/voice-to-claude/server.log`, macOS `~/Library/Logs/voice-to-claude/server.log`.
  JSON Lines, one event per line, rotated at 5 MB (3 old copies kept).
- Each dictation is one `completion` event: what Handy sent, the transcript, the
  API call's result (`api`: model, request ID, stop reason, token usage, duration, error; the
  prompt as a hash; never the key), the timing, the outcome (`ok`, `empty_input`, `bad_request`, `fallback_<reason>`) and what was pasted.
  Its `request_id` matches the response Handy received.
- **Something wrong?** Run `./collect-logs.sh` and attach the file it writes to a [GitHub issue](https://github.com/romychab/voice-to-claude/issues). It contains
  what you dictated, so look through it first.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Raw Ukrainian pasted | Handy falls back to your raw text whenever post-processing fails, silently. Run `./status.sh`: if the server is **NOT answering** (for example after moving this folder), run `./install.sh`. Otherwise the log names the reason, see the rows below. |
| `fallback_auth` or `fallback_no_key` | The API key is wrong, revoked or missing. Run `./install.sh --set-key`. |
| `fallback_no_credit` | The Console account is out of credit or hit a spend limit. Add credit in the Console. A low-credit 400 that the SDK doesn't classify can show up as `fallback_api_error`; the message in the log says so. |
| `fallback_connection` | No network, DNS failure or a blocked connection to `api.anthropic.com`. Check the internet; the next dictation retries. |
| `fallback_rate_limited` or `fallback_overloaded` | The API is busy or you hit a rate limit. A retry was attempted when time allowed; try again in a moment. |
| `fallback_bad_model` | The model name is wrong or the model rejects the request settings. Set `VTC_MODEL` back to `claude-haiku-5-5`: `VTC_MODEL=claude-haiku-5-5 ./install.sh`. |
| `fallback_refusal` | The model declined to answer. The raw text was pasted. |
| `fallback_truncated` | A very long dictation did not fit in one reply. Split it into shorter ones. |
| `fallback_internal` | An unexpected error in the service. Run `./collect-logs.sh` and attach the file to a GitHub issue. |
| `fallback_timeout` | A slow response. Raise the limit: `VTC_TIMEOUT=45 ./install.sh`. |
| Plain Ukrainian although the service works | You used the Transcribe Shortcut instead of the Post-Processing Hotkey. Check step 2.5. |
| Slow | A dictation normally takes about 1 s (one short Haiku reply). Much slower means the API or your network is slow; check `api.duration_ms` and `usage.output_tokens` in the log (hundreds of tokens for a short text would mean thinking is on). |
| Port already in use | Another program uses 8787: `VTC_PORT=8788 ./install.sh`, then update Handy's Base URL. |

## Privacy

- Audio never leaves your computer (Parakeet runs locally).
- The transcript goes to the Anthropic API under your own API account, like any API request. The key file is mode 600 in your home folder and never appears in logs or diagnostics.
- The service listens only on `127.0.0.1`. Don't expose the port or share it: it is for your personal dictation.
- Logs stay in your home folder and contain your dictation at the default `debug` level.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v   # fast tests; a fake API server stands in for the real one
tests/docker/run.sh                        # install/uninstall/status/collect-logs in Ubuntu + systemd (Docker)
```

## License

[Apache License 2.0](LICENSE)
