# Jetson voice assistant for Home Assistant

A local voice assistant running on a Jetson Orin Nano Super (8 GB). The Jetson
is a Home Assistant voice satellite and also hosts the speech and language
models; Home Assistant orchestrates the pipeline.

```
mic -> wake word -> Home Assistant Assist pipeline -> Bluetooth speaker
        (Jetson)      |            |             |
                     STT      command router    TTS
                   (Jetson)     (Jetson)      (Jetson)
                                   |
                 1. direct match -> device switched, nothing spoken
                 2. Home Assistant's built-in matcher
                 3. local LLM (with device and web search tools)
```

## Services

All run as systemd user services (`systemctl --user status 'va-*'`).

| Unit | What | Port | Runs on |
|---|---|---|---|
| `va-satellite` | [linux-voice-assistant](https://github.com/OHF-Voice/linux-voice-assistant): wake word ("Okay Nabu"), mic, speaker | 6053 (ESPHome API) | CPU |
| `va-stt` | `services/stt_server.py`: Parakeet TDT 0.6B v2 (int8) over Wyoming | 10300 | CPU |
| `va-tts` | Piper `en_US-lessac-medium` over Wyoming | 10200 | CPU |
| `va-router` | `services/router.py`: deterministic triage in front of the LLM | 8080 (OpenAI API, key required) | CPU |
| `va-llm` | llama.cpp `llama-server` with Qwen3.5-4B Q4_K_M | 8090 (localhost only) | GPU |
| `va-speaker` | `scripts/keep-speaker-connected.sh`: reconnects the Bluetooth speaker (`BT_SPEAKER_MAC` in `.env`) and keeps it the audio output | - | CPU |
| `va-watchdog` | `scripts/satellite-watchdog.py`: restarts `va-satellite` if it reports being disconnected from Home Assistant for 3 minutes in a row | - | CPU |
| `va-websearch` | `services/web_search_mcp.py`: the LLM's outside-world tools, `web_search` (Tavily) and `get_weather` (Home Assistant's weather entity for home, Open-Meteo for named places) | 8765 (`/mcp`) | CPU |

The GPU is reserved for the LLM. Parakeet on CUDA was measured at 123 ms versus
350 ms on CPU for a 3 s clip, but it costs 2.4-4 GB of the memory the LLM needs.

## How an utterance is handled

Home Assistant's llama.cpp integration points at the router, not at the LLM.
For each new utterance the router stops at the first stage that handles it:

1. **Direct** (`services/commands.py`, about 0.1 s). On/off, toggle and
   brightness commands are parsed with a fixed grammar and the spoken name is
   matched to an entity: exact name or alias, then with "light"/"lamp"
   interchangeable or dropped, then a distinctive part of one name, then a
   close misspelling that is clearly ahead of every other entity. The device is
   switched through Home Assistant's API and the reply is empty, so nothing is
   spoken (the satellite plays its short end-of-pipeline sound). Anything
   ambiguous is passed on rather than guessed.
   **Room readings** are answered the same way: "what's the temperature and
   humidity in the bedroom" reads that room's sensors (those with device class
   temperature or humidity) and speaks one sentence. With no room named it is
   the satellite's room; outdoor and forecast questions go to the LLM's
   weather tool.
2. **Built-in** (about 0.05 s). Home Assistant's own sentence matcher: media,
   lists, state questions, time. Device actions are silent; answers are spoken.
3. **LLM** (seconds). Everything else, with Home Assistant's device tools and
   the `web_search` and `get_weather` tools.

Only entities exposed to Assist are ever matched. "The lights" with no room
means the satellite device's area in Home Assistant, if it has one.

To see how a phrase would be read, without doing anything:

```sh
set -a; . ./.env; set +a
.venv/bin/python services/router.py --explain "turn off the kitchen lights"
```

`journalctl`-style history of real requests, with stage and timing:
`systemctl --user status va-router -n 30`.

## Home Assistant side

Integrations pointing at the Jetson: Wyoming (x2), ESPHome (`Jetson Voice`),
llama.cpp (`Qwen3.5 4b` agent at the router's address, with the Device control
and web-search tool sets) and Model Context Protocol (`web-search`). The
`Jetson Voice` pipeline ties them together; "prefer handling commands locally"
is off there because the router does that job. The agent's prompt is kept in
`config/assistant_prompt.txt`.

## Setup

### Before wiping the Jetson

Git does not hold `.env` (keys and tokens) or `state/` (wake words and
sensitivities). Save both on another computer:

```sh
# on the Jetson
(umask 077; tar czf ~/va-backup.tgz -C ~/voice-assistant-jetson-pi .env state)
# on the other computer
scp USER@JETSON:va-backup.tgz .
```

The archive contains secrets; do not commit it. Home Assistant keeps its own
side (integrations, pipeline, exposed entities). It reconnects by itself if the
Jetson comes back with the same IP address, the same Wi-Fi adapter (its MAC
address is the satellite's identity) and the same `LLAMA_API_KEY`.

### Clean install

For JetPack 7 (Ubuntu 24.04). Use the same user account setup, network
connection and IP address as before, then copy the backup back
(`scp va-backup.tgz USER@JETSON:`) and, on the Jetson:

```sh
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/bernardoct/voice-assistant-jetson-pi.git ~/voice-assistant-jetson-pi
cd ~/voice-assistant-jetson-pi
tar xzf ~/va-backup.tgz             # or: cp .env.example .env, chmod 600 .env, fill it in

sudo bash scripts/setup-system.sh   # 1. packages, CUDA, PulseAudio, Bluetooth, groups, no desktop
sudo reboot

cd ~/voice-assistant-jetson-pi
bash scripts/install.sh             # 2. Python, satellite, models, llama.cpp, services
bash scripts/pair-speaker.sh        # 3. with the speaker in pairing mode
```

`install.sh` downloads about 4 GB and compiles llama.cpp, which is the slow
part. It can be run again after a failure, or for single steps:
`bash scripts/install.sh llm`. Versions are pinned at the top of the script and
in `requirements/`. After editing a `requirements/*.in` file, regenerate its
`.txt`:

```sh
uv pip compile --python-version 3.12 --python-platform aarch64-manylinux_2_35 \
  --no-annotate requirements/services.in -o requirements/services.txt
```

Not in git: `.env`, `models/`, `state/`, `vendor/` (linux-voice-assistant and
llama.cpp) and the three virtualenvs: `.venv` (router, speech-to-text, web
search, watchdog), `.venv-tts` and `.venv-satellite`.

If the satellite does not start, `journalctl --user-unit va-satellite` lists
the microphones it found; the expected name is in `systemd/va-satellite.service`.

## Testing

```sh
.venv/bin/python -m pytest tests                                    # parser and matcher
.venv/bin/python scripts/ask.py "what is the capital of Australia"  # through Home Assistant
```

`ask.py` sends typed text through the real pipeline, so commands do act on
devices.

## Notes

- `--load-mode dio` on `llama-server` is required: without it the model sits in
  the page cache and the CUDA allocation fails.
- Memory is tight with everything loaded (under 1 GB free). Do not start other
  GPU services alongside.
- Ports 10200, 10300, 6053 and 8765 are unauthenticated on the LAN.
- The satellite's output is the Bluetooth speaker by name (`BT_SPEAKER_MAC`), not
  PulseAudio's default. If the speaker is not connected within a minute of the
  satellite starting, it starts on the default output instead; `va-speaker` makes
  the speaker the default once it connects.
- `va-satellite` starts through `scripts/run-satellite.sh`, which binds it to the
  interface that routes to `HA_URL`. Auto-detection can pick the Jetson's USB
  bridge (`l4tbr0`, 192.168.55.1) at boot; the log then shows
  `Server started (host=192.168.55.1...)` and Home Assistant never connects.
