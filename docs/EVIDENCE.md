# Verification evidence

Tested on December 7, 2026 on the workspace Mac. This report separates deterministic regressions, generated-audio tests with real models, and microphone checks with the built-in devices.

## Environment

| Item | Observed version or configuration |
| --- | --- |
| Host | Apple M2, Mac14,7, 8 GiB unified memory, arm64, macOS 27.2.1 build 26B131 |
| Browser | Google Chrome 158.0.8127.108 and Playwright 1.58.2 |
| JavaScript | Node 26.13.1, npm 11.20.0, React 19.2.4, TypeScript 5.9.3, Vite 7.3.8 |
| Python | Python 3.11.12, uv 0.13.13, FastAPI 0.135.1, Uvicorn 0.41.0, ONNX Runtime 1.24.2 |
| Speech detection and recognition | Silero VAD v6.2 ONNX, whisper.cpp 1.9.6 on CPU, Whisper base.en |
| Language model | llama.cpp 1.1.1 build 12977 at `1579b0254`, Metal, Qwen2.5-1.5B-Instruct Q4_K_M |
| Speech synthesis | Kokoro-82M v1.0 INT8 ONNX on CPU, kokoro-onnx 0.5.0, `af_heart`, 24 kHz observed |
| Fixture generation | macOS `say` with Samantha and Daniel, FFmpeg 8.1.1 |
| SQLite | Python runtime SQLite 3.54.1 |

## Commands and results

| Command or check | Actual result |
| --- | --- |
| `brew install whisper.cpp espeak-ng` | Installed whisper.cpp 1.9.6 and espeak-ng 1.52.0. Homebrew also updated llama.cpp to 1.1.1. |
| `whisper-server --help`, `llama-server --version`, Whisper source inspection and installed Kokoro signature inspection | Verified loopback launch flags, Whisper multipart `/inference` and verbose segment fields, llama.cpp version, and the Kokoro `from_session` / `create` API. The browser smoke test exercised llama.cpp JSON streaming and Kokoro's returned sample rate. |
| `.venv/bin/uv sync --locked --offline --python 3.11` and `npm --prefix frontend ci` | Both dependency lockfiles installed or resolved from the pinned set. |
| `scripts/models.sh` | Downloaded five model assets and verified all five SHA-256 digests. |
| `.venv/bin/ruff check backend`, `.venv/bin/ruff format --check backend`, `.venv/bin/pytest -q` | Lint and formatting passed. **23 tests passed**. Starlette emitted a TestClient/httpx deprecation warning. |
| `.venv/bin/uv run --locked pytest -q -k 'unsafe-baseline or guarded'` | Both paired cancellation cases passed. |
| `npm --prefix frontend run format`, `npm --prefix frontend run lint`, `npm --prefix frontend run typecheck`, `npm --prefix frontend test`, `npm --prefix frontend run build` | Formatting, lint, type checking and production build passed. **7 Vitest tests passed.** |
| `npm --prefix frontend audit` | Reported zero known vulnerabilities after updating the development dependencies and lockfile. |
| `CHEFTALK_DEMO=1 scripts/run.sh`, `curl -fsS http://127.0.0.1:8000/api/health`, `npm --prefix frontend run dev`, `curl -fsS http://127.0.0.1:5173/api/health` | Production app and Vite proxy both reported a ready local backend. Chrome rendered the production build at 1240 × 900 and 390 × 844. The mobile viewport had zero horizontal overflow. |
| `CHEFTALK_MODELS=.cheftalk/nonexistent CHEFTALK_DB=.cheftalk/missing-test.sqlite CHEFTALK_PORT=8013 scripts/run.sh` | Startup failed as expected and listed the missing weights with the model setup command. |
| `scripts/sample-audio.sh` and `CHEFTALK_CHROME='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' npm --prefix frontend run test:browser` | **1 Playwright test passed**, then passed again on the final source. Total runner times were 57.3 seconds and about 1 minute. It ran the built app in Chrome with real VAD, STT, Qwen and TTS. The browser test checks the demo flow, complete audio delivery, recipe switching, clearing progress, muting, and releasing the input track. |

Two additional command-line checks passed. A local Python probe called the live Qwen adapter and action validator against 13 supplied phrases. All 13 selected the expected tool, including pause, resume and “What do I do next?” This was a text check. A separate Python WebSocket probe restarted Uvicorn with the explicit fake adapter. The new process restored the remembered step, returned the original receipt without advancing, rejected the session-only credential and then confirmed zero checkpoint and receipt rows after Clear Memory.

Backend regression coverage includes invalid and ambiguous actions, boundary steps, capture gaps and queue bounds, lost acknowledgment, replay after store reconstruction and policy changes, concurrent credentials, stale connections, cancellation after TTS begins, SQLite write failure, recipe file errors and WebSocket origin restrictions. The browser tests inject generated speech through a real Web Audio MediaStream. They exercise the production worklet and playback logic while bypassing the physical microphone.

## Before and after cancellation

The test-only baseline and guarded runs use the same fake audio, in-memory request and 35 ms delayed read-only substitution. Both interrupt the substitution with a new turn before it finishes. The baseline deliberately routes the old tool result under the new turn's tag.

| Condition | Trials | Old lookups completed after cancellation | Stale results reaching the playback path | Stale PCM packets emitted |
| --- | ---: | ---: | ---: | ---: |
| Faulty test-only baseline | 1 | 1 | 1 | 5 |
| Guarded backend, same test fixture | 1 | 1 | 0 | 0 |
| Guarded built app, real models and virtual speech | 1 substitution trial in the measured run | 1 | 0 | 0 |

The baseline test sends audio into the backend playback queue and uses fake synthesis. The browser unit test separately rejects audio tagged with invalidated turns or earlier generations. In the real-model run, the trace records that the replacement arrived 728 ms after the lookup started. The old lookup finished 5,001 ms after its start. Its substitution text and PCM were both absent from the WebSocket reply stream.

## Timing samples

These are observations from one passing real-model browser run, with earlier runs used to diagnose the setup. Chrome received generated 16 kHz speech resampled into a 48 kHz virtual microphone stream, then sent worklet output to the backend on the same host. No ambient noise, speaker volume or physical distance applied to the generated-input run. The real-model run used 544 ms endpoint silence.

| Measurement | Observed results | Clock and interpretation |
| --- | --- | --- |
| VAD last-voiced window to first scheduled reply audio | 3,950 ms for pancake start, 3,965 ms for interrupted-tool replacement, 2,964 ms for oatmeal switch, 3 observations | Browser monotonic timestamps, first buffer scheduled with Web Audio lead and browser-reported base latency. These are proxies for audible response latency. |
| Generated speech onset to VAD event received | 51, 95, 89, 83, 91, 88, 106, 9, 103 ms, 9 sampled utterances | The test estimates source onset as the first 10 ms above its RMS threshold and measures browser receipt of the server event on the same browser clock. Includes capture and transport. The detector consistently used 32 ms between its first qualifying window and its second. |
| Stop event receipt to playback stop call | 0.1, 0, 0, 0, 0.1, 0.1 ms, 6 turn stops | Browser monotonic handler duration at the available clock resolution. Server stop-to-ack samples were 1, 13, 1, 0, 1, 1 ms and use the server clock alone. The first barge-in canceled active playback. Several later invalidations occurred before synthesis produced audio. |
| Reconnect to authoritative checkpoint | 27 ms from reconnect socket creation to snapshot. 488 ms from browser test action to receipt including backoff. 448 ms from server's injected drop event to checkpoint restored. | Separate browser, test runner and server time differences. The test restored pancake step two. |
| Startup | 11,218 ms first observed backend start. Subsequent starts logged 2,526 ms, 2,747 ms, 1,681 ms and 2,716 ms. | Server monotonic model startup duration. OS disk and Metal caches were live. There was no reboot or cache flush. |
| Memory | Python 262,064 KiB, Whisper 257,616 KiB, llama.cpp 1,033,296 KiB. Sum about 1,517 MiB. | Single `ps` RSS snapshot during an earlier passing real-model speech run. Shared pages and Metal accounting mean this sum is not peak or total device memory. |

The repeat run measured a 2,922 ms onset-to-event outlier on its first virtual utterance. The other eight observations in that run ranged from 19 to 111 ms. The cause of the first-utterance delay was not isolated.

Three responses transmitted audio before interruption or completion in the representative run, with 20, 38 and 83 PCM chunks respectively. The oatmeal reply reached browser `played`. “What do I do next?” advanced oatmeal to step two. The browser test then asked for the current step after clearing memory and received “There's no active recipe.”

## Physical check and limits

Chrome opened the **MacBook Pro Microphone (Built-in)** and reported mono 48 kHz capture, a 48 kHz AudioContext, echo cancellation and noise suppression enabled, and automatic gain disabled. The output device was the MacBook Pro Speakers at system volume 13/100. The phrase source was `afplay` on the same Mac. Speaker-to-mic geometry was the built-in layout, with distance and room noise unmeasured.

- Headless Chrome, source gain 1, one playback trial. The capture track opened. There were zero VAD starts, zero transcribed requests and zero assistant audio chunks.
- Headed Chrome, source gain 2, one playback trial. The microphone analyser reported quiet RMS about 0.00113 and a playback-window sample peak about 0.00230 RMS. No request or reply was attributable to that sample. A later onset appeared during an overlapping session and was excluded.
- These tests verify device access and live signal availability. They do not establish whether the processed track attenuated the test source due to room levels, device processing, or echo cancellation. No external recording was made. Human speech onset, audible playback timing, speaker barge-in and false-trigger rates with another talker, kitchen noise, varying distances, and headphones remain unmeasured.
- The simulated transport fault closed the application WebSocket on one machine. The paired HTTPS LAN configuration and a real Wi-Fi outage were not tested.

One observed recognition limitation was reproducible with the Samantha-generated “What can I use instead of butter?” clip. Whisper base.en heard “bother,” and ChefTalk asked for clarification instead of guessing an ingredient. The same words spoken by the generated Daniel voice transcribed as “butter” and exercised the delayed lookup. The smoke test also demonstrates clarification on a request containing two candidate step numbers.

## Conversational replies

A subsequent real-model browser run added “And the milk?” immediately after the flour reply finished. ChefTalk answered with the milk quantity, kept the same step, and still passed playback interruption, delayed-tool cancellation, reconnect, recipe switching and memory clearing. The revised build passed 25 backend tests, 7 frontend tests and 1 real-model browser test with generated speech. The follow-up run used the same model and hardware configuration described above.
