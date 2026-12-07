# CookTalk (ChefTalk)

CookTalk (package and app name **ChefTalk**) is an offline, interruptible, hands-free voice cooking assistant. Start the microphone once, speak a request, and interrupt the spoken reply whenever you need to. Ask a short follow-up such as *"And the milk?"* after an ingredient question to keep the conversation going. Speech recognition runs after each utterance ends, Kokoro streams synthesized audio in chunks per phrase, and all four AI models run locally on the same machine as the Python backend.

## Contents

- [Features](#features)
- [Supported recipes and example commands](#supported-recipes-and-example-commands)
- [Run on macOS](#run-on-macos)
- [Project structure](#project-structure)
- [Check the application](#check-the-application)
- [Settings](#settings)
- [Architecture](#architecture)
- [Protocol and recovery](#protocol-and-recovery)
- [Troubleshooting](#troubleshooting)
- [Model attribution](#model-attribution)
- [Documentation](#documentation)

## Features

- **Hands-free barge-in interruption:** Speak mid-reply to immediately invalidate the active turn (`turn_invalidated`), halt browser playback, and fence off stale Whisper, Qwen, tool, or Kokoro outputs.
- **Multi-turn conversational context:** Remembers up to four completed turns in live memory so follow-ups like *"And the milk?"* resolve naturally without changing the active recipe step.
- **Validated recipe actions:** `llama.cpp` (`Qwen2.5-1.5B-Instruct`) emits structured JSON actions checked by a deterministic validator before any step, ingredient, or substitution fact is spoken.
- **Four local models on one machine:** Silero VAD v6.2 ONNX, `whisper.cpp` (`base.en`), `llama.cpp` (`Qwen2.5-1.5B-Instruct Q4_K_M`), and Kokoro-82M v1.0 INT8 ONNX (`af_heart`).
- **Session-only by default with opt-in persistence:** Transient WebSocket drops recover from live process state; enabling **Remember recipe progress** stores checkpoints and idempotency receipts in SQLite without saving raw microphone audio or transcripts.

## Supported recipes and example commands

CookTalk ships with two validated recipes in [recipes.json](backend/cheftalk/data/recipes.json):

- **Eggless pancakes** (`4` steps): *Mix the dry ingredients*, *Make the batter*, *Heat the skillet*, *Cook and flip* (with substitutions for unsalted butter and milk).
- **Cinnamon oatmeal** (`3` steps): *Bring water to a boil*, *Simmer the oats*, *Season and serve* (with a substitution for brown sugar).

Example voice requests:

- *"Start the pancake recipe."*
- *"Wait, skip to step two."*
- *"How much flour do I need?"* followed by *"And the milk?"*
- *"What can I use instead of butter?"*
- *"Pause."* / *"Resume."* / *"What do I do next?"*
- *"Switch to cinnamon oatmeal."*

## Run on macOS

Install Python 3.11, Node 22.12+ and uv. The tested native binaries were whisper.cpp 1.9.6 and llama.cpp 1.1.1. The [verification report](docs/EVIDENCE.md) records the full environment.

```sh
git clone https://github.com/gk2work/CookTalk.git
cd CookTalk
brew install python@3.11 node uv whisper.cpp llama.cpp espeak-ng
uv sync --locked --python 3.11
npm --prefix frontend ci
scripts/models.sh
npm --prefix frontend run build
scripts/run.sh
```

Open **http://127.0.0.1:8000** in Chrome. Select **Start session**, grant microphone access, and say “Start the pancake recipe.” Keep a single backend process. It owns the two native model servers, starts them on loopback, and shuts them down when you press Ctrl+C. Dependencies and model weights download during setup. Inference and the built UI use local files and loopback connections at runtime.

Run `CHEFTALK_DEMO=1 scripts/run.sh` for the interview. This enables the five-second substitution lookup and the **Drop WebSocket once** button in **Developer tools**. See the [three-minute demo guide](docs/DEMO.md).

If ChefTalk is already running in the requested mode, the launcher prints its address. Stop the existing process before changing environment settings or restarting the Python backend. Use Ctrl+C in the terminal that started ChefTalk or send SIGTERM to its Uvicorn process so it can shut down both model servers.

For Vite development, run the backend and then run `npm --prefix frontend run dev`. Open **http://127.0.0.1:5173**. The Vite proxy forwards API and WebSocket traffic to the backend. Restart the backend after Python changes so that it releases and reloads the model processes cleanly.

`CHEFTALK_MODE=fake scripts/run.sh` explicitly selects the rule-based development adapter. It supports a limited command vocabulary via the test transcript protocol and plays a test tone. The UI labels this mode and microphone transcription is unavailable. The real-model configuration is the default.

## Project structure

```text
.
├── backend/
│   ├── cheftalk/
│   │   ├── app.py              # FastAPI app, HTTP endpoints, WebSocket lifecycle, static UI serving
│   │   ├── audio.py            # PCM framing, VAD utterance accumulator, WAV encoding
│   │   ├── config.py           # Environment configuration and path resolution
│   │   ├── dialogue.py         # Intent parsing, follow-up resolution, validated response formatting
│   │   ├── models.py           # Silero VAD, whisper.cpp, llama.cpp, Kokoro ONNX, and fake adapters
│   │   ├── recipes.py          # Recipe catalog loader, schema validation, action validator
│   │   ├── session.py          # Session state, turn fencing, cancellation, idempotency receipts
│   │   ├── store.py            # SQLite checkpoint and receipt persistence
│   │   ├── wire.py             # Typed v1 control messages and 24-byte binary frame codecs
│   │   └── data/
│   │       ├── recipes.json    # Validated starter recipe catalog
│   │       └── voice.json      # Kokoro voice configuration (af_heart, en-us)
│   └── tests/                  # Pytest unit, session, cancellation, and WebSocket integration tests
├── frontend/
│   ├── src/
│   │   ├── audio.ts            # Area-average resampler, binary packetizer, Web Audio scheduler
│   │   ├── capture.worklet.ts  # AudioWorklet processor with bounded capture credits
│   │   ├── client.ts           # WebSocket client, reconnect backoff, session state store
│   │   ├── main.tsx            # React UI, recipe panel, transcript, and developer trace tools
│   │   ├── protocol.ts         # Shared TypeScript protocol and snapshot types
│   │   └── style.css           # Application styling
│   └── tests/                  # Vitest unit tests and Playwright real-model browser smoke test
├── scripts/
│   ├── models.sh               # Downloads and SHA-256-verifies Silero, Whisper, Qwen, and Kokoro assets
│   ├── run.sh                  # Launches Uvicorn on loopback with WebSocket frame limits
│   ├── sample-audio.sh         # Generates macOS speech fixtures for Playwright browser tests
│   └── sarvam_smoke.py         # Optional standalone Sarvam AI chat completion smoke check
└── docs/
    ├── DEMO.md                 # Three-minute live demonstration script
    ├── EVIDENCE.md             # Hardware environment, test results, and latency measurements
    └── USER_DISCOVERY.md       # First-100-users recruitment and evaluation plan
```

## Check the application

```sh
uv sync --locked --python 3.11
uv run --locked ruff check backend
uv run --locked ruff format --check backend
uv run --locked pytest -q

npm --prefix frontend run format
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

For a real-model browser smoke test, install `ffmpeg` and generate the supplied English phrases on macOS. Start the built app with `CHEFTALK_DEMO=1 scripts/run.sh` on port 8000, then run these commands in another terminal.

```sh
scripts/sample-audio.sh
CHEFTALK_CHROME='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' npm --prefix frontend run test:browser
```

The script uses the macOS Samantha and Daniel voices. Ensure both are available in System Settings. Alternatively, `npm --prefix frontend exec -- playwright install chromium` installs the Playwright browser during setup. Omit `CHEFTALK_CHROME` when using that browser. `CHEFTALK_BROWSER_URL` can target an allowed alternate origin.

The test supplies speech to a browser MediaStream and checks real Silero, Whisper, Qwen and Kokoro output through the AudioWorklet, WebSocket and Web Audio code. It exercises both types of interruption, reconnect, recipe switching, and memory clearing. The short-lived sample recordings go under the ignored `.cheftalk/samples` directory.

## Settings

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `CHEFTALK_MODE` | `local` | Four local models, or `fake` for the deterministic development adapter |
| `CHEFTALK_MODELS` | `models/` | Model directory for setup and runtime |
| `CHEFTALK_WHISPER_MODEL` | `ggml-base.en.bin` | Set to `ggml-tiny.en.bin` or `ggml-tiny.en-q5_1.bin` in both setup and runtime to try a smaller model |
| `CHEFTALK_WHISPER_SERVER` / `CHEFTALK_LLAMA_SERVER` | `whisper-server` / `llama-server` | Executables or absolute paths |
| `CHEFTALK_WHISPER_PORT` / `CHEFTALK_LLAMA_PORT` | `18092` / `18091` | Private loopback inference ports |
| `CHEFTALK_PORT` | `8000` | Application port used by the run script |
| `CHEFTALK_ORIGINS` | HTTP localhost and 127.0.0.1 on ports 8000 and 5173 | Comma-separated exact origins, including scheme and port |
| `CHEFTALK_DEV_BACKEND` | `http://127.0.0.1:8000` | Vite proxy destination |
| `CHEFTALK_DB` | `.cheftalk/progress.sqlite` | SQLite checkpoint database |
| `CHEFTALK_RECIPES` | Bundled `recipes.json` | Validated recipe catalog |
| `CHEFTALK_VAD_ONSET` / `CHEFTALK_VAD_RELEASE` | `0.60` / `0.36` | Silero speech onset and release thresholds |
| `CHEFTALK_ENDPOINT_MS` | `544` | Required quiet time, rounded up to a 32 ms window |
| `CHEFTALK_RESUME_TTL` | `86400` | Fixed credential lifetime in seconds from creation |
| `CHEFTALK_DEMO` / `CHEFTALK_TOOL_DELAY` | off / `5` | Enable developer transport fault and delayed substitution, with delay in seconds |

The setup script pins model versions and validates SHA-256 before installing each file. The models total about 1.4 GB on disk. Downloaded models, recordings, logs, build outputs and SQLite files are ignored by Git.

## Architecture

```mermaid
flowchart LR
    Mic["Browser microphone"] --> Worklet["AudioWorklet<br/>Downmix and resample"]
    Worklet -->|16 kHz PCM| WS["FastAPI WebSocket"]
    WS --> Silero["Silero VAD<br/>Utterance assembly"]
    Silero -->|Completed utterance| Whisper["whisper.cpp<br/>base.en"]
    Whisper --> Qwen["llama.cpp<br/>Qwen2.5-1.5B-Instruct Q4_K_M"]
    Qwen --> Tools["Validated recipe actions<br/>and response formatting"]
    Tools <-->|Opt-in checkpoint and receipts| DB["SQLite"]
    Tools --> Kokoro["Kokoro 82M ONNX"]
    Kokoro -->|Tagged PCM chunks| WS
    WS --> Audio["Web Audio playback"]
    Silero -. "New speech invalidates prior turn" .-> WS
```

The browser requests echo cancellation, noise suppression and mono capture. The worklet uses the AudioContext capture clock and a stateful area-average resampler. Audio is assembled in 512-sample windows with two-window onset, 256 ms of pre-roll, a minimum of five voiced windows, a configurable endpoint, and a 12-second maximum. Silero carries 64 samples of context and its recurrent state within each continuous stream. Capture gaps reset both. Whisper receives in-memory WAV via its multipart `/inference` endpoint and returns segments for confidence filtering. llama.cpp streams a JSON action through its local chat endpoint. The validator checks explicitly named steps and ingredients and distinguishes pause, resume and relative navigation. Validated recipe tools generate the facts in every reply. Kokoro returns PCM at its own output rate, observed at 24 kHz with `af_heart`.

The backend has one inference slot per stage, one shared model instance per stage, and one FastAPI worker. VAD and Kokoro run outside the receive loop. Qwen's context is 2,048 tokens and its response is capped at 85 tokens. Switching turns closes the Qwen stream. Running Whisper or Kokoro calls can finish privately while their slot stays occupied. The turn fence rejects their outputs. A delayed demo lookup intentionally runs to completion after interruption, then fails the same fence.

## Protocol and recovery

The browser opens `/api/voice` and sends a v1 `hello` with an optional 43-character opaque credential. The server validates the origin and credential and sends `ready` with an authoritative snapshot before capture starts. Every subsequent control includes `v: 1` and `generation`. Turn events carry `turn`, `utterance` and a server-generated operation ID. `stop` tells the browser to stop and clear playback for that tag. The browser responds with `stopped` after calling stop, and uses `played` only after all nodes finish. The backend records up to four completed turns in live memory for follow-ups. An interrupted reply is excluded.

Both binary directions use a **24-byte little-endian header**, followed by signed 16-bit mono PCM.

| Offset | Encoding | Field |
| --- | --- | --- |
| 0 | 2 bytes | ASCII `CT` |
| 2 | uint8 | Wire version `1` |
| 3 | uint8 | Kind `1` capture or `2` playback |
| 4 | uint32 | Connection generation |
| 8 | uint32 | Turn ID, zero for capture |
| 12 | uint32 | Utterance ID, zero for capture |
| 16 | uint32 | Sequence, reset per capture epoch or playback turn |
| 20 | uint32 | Sample rate in Hz |

Capture payloads are exactly 1,024 bytes at 16 kHz. Playback payloads are at most 4,096 bytes and must contain whole samples. The browser checks connection, turn, utterance and sequence before scheduling. The standard launcher limits WebSocket messages to 4,120 bytes. Control payloads are capped at 2,048 bytes and validated by type. The capture worklet allows eight pending frames, WebSocket capture pauses above 24 KiB, and the server queues at most 20 capture frames. Overflow drops the incomplete utterance and tells the user to retry. The server output queue holds 48 packets. Browser playback is bounded by 24 seconds of queued audio and 300 nodes. An overloaded client stops or reconnects.

Each session’s ownership checks, SQLite commit, and in-memory state assignment run serially on the event loop with no suspension between them. A mutation can land only while its turn owns the active generation. Once committed, it survives interrupted speech. The client can query the original outcome with `retry` and the operation ID from its turn event. An uncommitted or pruned receipt yields `found: false`. The client does not replay microphone frames or execute a replacement mutation. Receipts are scoped per session and limited to the most recent 32.

**Session-only is the default.** A transient loss restores the current process’s checkpoint and last completed exchanges. A backend restart loses session-only progress. Remembering writes the recipe ID, step, paused flag, timestamps, credential hash and structured idempotency receipts together in SQLite. Receipts contain the action and before/after recipe state. The application does not persist microphone audio or transcripts. A remembered credential can be used to reopen the session until its expiry. A newer connection with the same credential replaces the old socket.

Withdrawing consent deletes the checkpoint and its receipts from SQLite while keeping the live recipe and recent receipts in the backend process. **Clear memory** cancels the current turn, erases the active recipe, clears receipts and conversation context, and turns remembering off. The UI clears its transcript. **End** releases browser audio resources and drops the backend’s active session object. An opt-in checkpoint remains recoverable until cleared or expired. SQLite removal is logical deletion.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Missing models or server executables | Run `scripts/models.sh`, check `CHEFTALK_MODELS`, and verify `whisper-server --help` and `llama-server --version`. If a checksum fails, move the corrupt file aside and rerun setup. |
| Mic permission or device error | Use localhost or trusted HTTPS. Allow the mic in site and macOS privacy settings, select the correct input device, then start again. |
| Playback suspended | Select **Resume audio**, then ask to repeat the step. |
| Unclear speech, self-triggering, fan noise, or gaps | Speak one short request at a time, reduce background noise or speaker volume, and use headphones to isolate recognition from speaker echo. Tune VAD thresholds only after checking the trace. |
| No reply or slow local inference | Check the developer trace for the failed stage. Close memory-heavy apps, keep one backend process, or try the smaller English Whisper model. |
| Reconnect fails | Check the backend and exact allowed origin, then select **Retry**. If session-only state expired or the backend restarted, start a recipe again. |
| SQLite or catalog error | Verify the database directory is writable and the recipe file matches the bundled schema. A failed write leaves the previous committed state in place. |

### Optional paired LAN setup

The default runs on loopback. For an intentional two-device test, keep Uvicorn on loopback and put a password-protected HTTPS reverse proxy on the private LAN. The following Caddyfile assumes the Mac's private IP is `192.168.1.20`. Replace it and the password hash for your machine and allow the port only from the test network.

```caddyfile
https://192.168.1.20:8443 {
    bind 192.168.1.20
    tls internal
    basic_auth {
        cook REPLACE_WITH_CADDY_PASSWORD_HASH
    }
    reverse_proxy 127.0.0.1:8000
}
```

Generate a private one-time pairing password and run `caddy hash-password` to produce the hash. Start the app with `CHEFTALK_ORIGINS=https://192.168.1.20:8443 scripts/run.sh` and start Caddy with the above file. Transfer the Caddy local CA certificate from its data directory to the second device over a trusted channel. Verify its SHA-256 fingerprint before trusting it in the browser/device. Share the temporary password directly with the demo participant. On the second device, open the HTTPS URL and authenticate before enabling the mic. Revoke the pairing by stopping Caddy and remove temporary CA trust after the demo. The private model ports remain on loopback. See the [Caddy local HTTPS documentation](https://caddyserver.com/docs/automatic-https#local-https) and [authentication directive](https://caddyserver.com/docs/caddyfile/directives/basic_auth).

## Model attribution

- Silero VAD v6.2 ONNX, MIT. [Source and license](https://github.com/snakers4/silero-vad/tree/v6.2).
- OpenAI Whisper English weights and ggml-org whisper.cpp, MIT. [Whisper license](https://github.com/openai/whisper/blob/main/LICENSE), [whisper.cpp license](https://github.com/ggml-org/whisper.cpp/blob/master/LICENSE), [converted weights](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1).
- Qwen2.5-1.5B-Instruct Q4_K_M weights, Apache-2.0. llama.cpp runtime, MIT. [Qwen weights](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/tree/91cad51170dc346986eccefdc2dd33a9da36ead9), [llama.cpp license](https://github.com/ggml-org/llama.cpp/blob/master/LICENSE).
- Hexgrad Kokoro-82M v1.0 weights, Apache-2.0, packaged in the kokoro-onnx v1.0 ONNX release. The app uses the INT8 model and the `af_heart` voice from the upstream voice pack. [Kokoro model card](https://huggingface.co/hexgrad/Kokoro-82M), [ONNX release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0), [adapter license](https://github.com/thewh1teagle/kokoro-onnx/blob/main/LICENSE).

## Documentation

- [Demo guide](docs/DEMO.md)
- [Verification evidence](docs/EVIDENCE.md)
- [First 100 users plan](docs/USER_DISCOVERY.md)
