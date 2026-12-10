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

All run as systemd user services (`systemctl --user status 'va-*'`), except
two system services: nginx, which serves the LLM at `https://llm.local` (see
below), and `va-wifi-watchdog`.

| Unit | What | Port | Runs on |
|---|---|---|---|
| `va-satellite` | [linux-voice-assistant](https://github.com/OHF-Voice/linux-voice-assistant): wake word ("Okay Nabu"), mic, speaker | 6053 (ESPHome API) | CPU |
| `va-stt` | `services/stt_server.py`: Parakeet TDT 0.6B v2 (int8) over Wyoming | 10300 | CPU |
| `va-tts` | Piper `en_US-lessac-medium` over Wyoming | 10200 | CPU |
| `va-router` | `services/router.py`: deterministic triage in front of the LLM | 8080 (OpenAI API, key required) | CPU |
| `va-llm` | llama.cpp `llama-server` with Qwen3.5-4B Q4_K_M; its chat page gets the voice tools through `services/mcp_stdio_bridge.py` | 8090 (OpenAI API and chat page, key required for the API) | GPU |
| `va-speaker` | `scripts/keep-speaker-connected.sh`: reconnects the Bluetooth speaker (`BT_SPEAKER_MAC` in `.env`) and keeps it the audio output | - | CPU |
| `va-watchdog` | `scripts/satellite-watchdog.py`: restarts `va-satellite` if it reports being disconnected from Home Assistant, or Home Assistant is unreachable, for 3 minutes in a row; if a wake word gets no reply within 30 s, plays a falling tone and restarts it at once | - | CPU |
| `va-wifi-watchdog` | `scripts/wifi-watchdog.sh` (system service, root): reconnects Wi-Fi when it has been disconnected for a minute | - | CPU |
| `va-websearch` | `services/web_search_mcp.py`: the LLM's own tools: `web_search` (Tavily), `get_weather` (Home Assistant's weather entity for home, Open-Meteo for named places) and `add_to_shopping_list` | 8765 (`/mcp`) | CPU |
| `va-mdns` | `scripts/publish-mdns.sh`: advertises `llm.local` at the Jetson's current address | - | CPU |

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
   **Shopping list** additions are handled here too, because Home Assistant
   adds everything named as a single item. "Add milk, eggs and bread to the
   shopping list" (or "grocery list", "groceries") is split at the commas and at "and", and
   each item is added to `todo.shopping_list` and read back. Products with
   "and" in their name are kept whole if they are in `KEEP_TOGETHER` in
   `services/commands.py`. Items run together with no comma or "and" between
   them in the transcript stay one item.
2. **Built-in** (about 0.05 s). Home Assistant's own sentence matcher: media,
   lists, state questions, time. Device actions are silent; answers are spoken.
3. **LLM** (seconds). Everything else, with Home Assistant's device tools and
   the `web_search`, `get_weather` and `add_to_shopping_list` tools. The last
   takes a list of items and adds each one separately, like the shopping list
   stage; Home Assistant's own list tool would store them as one item.

Only entities exposed to Assist are ever matched by name. "The lights" with no room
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

```sh
sudo bash scripts/setup-system.sh   # once: Bluetooth audio, audio libs, lingering, Wi-Fi watchdog
sudo bash scripts/setup-https.sh    # once: https://llm.local (nginx, certificates)
cp .env.example .env                # fill in keys
bash scripts/install-services.sh    # install, enable and start the units
```

Not in git: `.env`, `models/`, `vendor/` (the linux-voice-assistant clone),
`state/` and the three virtualenvs (`.venv` for STT and web search, `.venv-tts`,
`.venv-satellite`). `va-llm` uses the llama.cpp build in `~/embedding/llama.cpp`.

## https://llm.local

nginx (`config/nginx-llm.conf`) handles HTTPS on port 443 and passes requests to
`va-llm` on 8090. Port 80 redirects to HTTPS and serves the CA certificate.
Direct access on 8090 still works.

No API key is needed from the LAN (10/8, 172.16/12, 192.168/16): nginx adds
`LLAMA_API_KEY` itself, from `/etc/nginx/llm-local-key.conf`, which
`setup-https.sh` writes from `.env` (root only). Rerun `setup-https.sh` after
changing the key. Other addresses, and port 8090, still need the key. Anyone
on the LAN can therefore use the chat page and its tools, devices included.

The chat page has the voice assistant's tools: `web_search`, `get_weather` and
`add_to_shopping_list` from `va-websearch`, and Home Assistant's device tools
from its Model Context Protocol Server integration (`/api/mcp`, entities
exposed to Assist only). `llama-server` runs them itself (`--mcp-servers-config
config/llm-mcp.json`), which takes MCP servers on stdio only, so
`services/mcp_stdio_bridge.py` relays each one to its HTTP address. They are
offered to the chat page only: API callers, such as Home Assistant through the
router, still get just the tools they send. The chat page's default system
message is in `config/llm-chat-ui.json`. `HassBroadcast` is left out: the 4B
model picked it for ordinary light commands, which would have spoken them
through the house.

`llama-server` lists the tools once, at start. If Home Assistant or
`va-websearch` is down then, the bridge offers the list it saved last time
(`state/mcp-tools-*.json`), and the tools work once the server is back. Tools
added in Home Assistant later appear after `systemctl --user restart va-llm`.

No public authority issues certificates for `.local` names, so
`setup-https.sh` creates a local CA, limited to `llm.local`. Each device must
trust it once: download `http://llm.local/ca.crt`, check that its SHA-256
fingerprint matches the one the script printed, and add it as a trusted root.
To print the fingerprint again:

```sh
openssl x509 -in /etc/ssl/llm-local/ca.crt -noout -fingerprint -sha256
```

The server certificate lasts 820 days and does not renew itself. Rerun
`setup-https.sh` before then; devices keep trusting the same CA, which lasts 10
years. Keys stay in `/etc/ssl/llm-local`, readable only by root.

## Testing

```sh
.venv/bin/python -m pytest tests                                    # parser, matcher, shopping list, MCP bridge
.venv/bin/python scripts/ask.py "what is the capital of Australia"  # through Home Assistant
```

`ask.py` sends typed text through the real pipeline, so commands do act on
devices.

## Notes

- `--load-mode dio` on `llama-server` is required: without it the model sits in
  the page cache and the CUDA allocation fails.
- Memory is tight with everything loaded (under 1 GB free). Do not start other
  GPU services alongside.
- For chat from a browser or another app, use `https://llm.local` or port 8090,
  not the router on 8080: the router acts on commands and shopping list
  requests without asking the model. The LLM takes
  one request at a time, so a long chat reply delays voice questions that need
  it. Traffic to either port is not encrypted (`https://llm.local` is); keep
  them, and ports 80 and 443, off the internet.
- `--cache-ram 0` on `llama-server` turns off its cache of earlier prompts,
  which can grow to 8 GB by default. The latest prompt is still reused, but
  switching between chat and voice can make the next first reply slower.
- `--ctx-checkpoints 4` limits the conversation snapshots `llama-server` keeps.
  With the default of 32, long chats steadily use more memory; with 4, voice
  replies were just as fast.
- Keep `--ctx-size` at 8192: Home Assistant's prompt alone (instructions, tools
  and devices) was about 4,400 tokens, so 4096 is too small.
- `va-stt` gives freed memory back to the system after loading and after each
  reply. It is usually about 0.8 GB instead of 1.2 GB, but has been seen at
  1.05 GB while idle, for reasons not found; it dropped back after the next use.
- Ports 10200, 10300, 6053, 6055 and 8765 are unauthenticated on the LAN.
- The satellite's output is the Bluetooth speaker by name (`BT_SPEAKER_MAC`), not
  PulseAudio's default. If the speaker is not connected within a minute of the
  satellite starting, it starts on the default output instead; `va-speaker` makes
  the speaker the default once it connects.
- `va-satellite` starts through `scripts/run-satellite.sh`, which binds it to the
  interface that routes to `HA_URL`. Auto-detection can pick the Jetson's USB
  bridge (`l4tbr0`, 192.168.55.1) at boot; the log then shows
  `Server started (host=192.168.55.1...)` and Home Assistant never connects.
- After the router drops, NetworkManager can fail the Wi-Fi connection with
  reason `no-secrets` and stop retrying, leaving the Jetson offline (no SSH)
  until a reboot. `va-wifi-watchdog` reconnects it. It is copied to
  `/usr/local/sbin`, so after editing `scripts/wifi-watchdog.sh` run
  `sudo bash scripts/install-wifi-watchdog.sh` again. It also reconnects Wi-Fi
  disconnected on purpose; stop it first (`sudo systemctl stop va-wifi-watchdog`).
- While the network is down the satellite can still believe it is connected:
  the wake word plays the chime, the command goes nowhere, and later wake words
  are ignored. The falling tone from `va-watchdog` marks this case.
