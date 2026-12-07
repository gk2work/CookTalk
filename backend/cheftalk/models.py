import asyncio
import json
import logging
import re
import shutil
import socket
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import suppress
from pathlib import Path

import httpx
import numpy as np
import onnxruntime as ort
from kokoro_onnx import Kokoro

from .audio import RATE, WINDOW, wave_bytes
from .config import Settings
from .dialogue import PROMPT, Exchange, fake_action, parse_action
from .recipes import Action, Progress, Recipe

LOG = logging.getLogger("cheftalk")
VOICE = json.loads((Path(__file__).parent / "data" / "voice.json").read_text())


def ort_session(path: Path, threads: int) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


class Silero:
    def __init__(self, session: ort.InferenceSession):
        self.session = session
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)
        self.rate = np.array(RATE, dtype=np.int64)

    def __call__(self, pcm: bytes) -> float:
        samples = np.frombuffer(pcm, dtype="<i2", count=WINDOW).astype(np.float32) / 32768
        samples = np.concatenate((self.context, samples.reshape(1, WINDOW)), axis=1)
        probability, self.state = self.session.run(
            None,
            {"input": samples, "state": self.state, "sr": self.rate},
        )
        self.context = samples[:, -64:]
        return float(probability.item())


def usable_text(value: str) -> str:
    value = re.sub(r"\[[^\]]*\]|\([^)]*\)|[♪♫]", "", value).strip()
    if len(value) > 480 or not re.search(r"[a-zA-Z]{2,}", value):
        return ""
    if value.lower().strip(".!? ") in {"thanks for watching", "you", "bye"}:
        return ""
    words = re.findall(r"[a-z]+", value.lower())
    if len(words) > 6 and len(set(words)) <= 2:
        return ""
    return value


def speech_segments(text: str) -> list[str]:
    """Keep a short reaction with the sentence it introduces, without buffering the whole reply."""
    spoken = text.translate(
        str.maketrans({"¼": "one quarter", "½": "one half", "¾": "three quarters"})
    )
    groups: list[str] = []
    for sentence in re.split(r"(?<=[.?!])\s+", spoken.strip()):
        if not sentence:
            continue
        if (
            groups
            and min(len(groups[-1]), len(sentence)) <= 40
            and len(groups[-1]) + len(sentence) <= 110
        ):
            groups[-1] = f"{groups[-1]} {sentence}"
        else:
            groups.append(sentence)
    return groups


class ModelBusy(RuntimeError):
    pass


class LocalModels:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.processes: list[asyncio.subprocess.Process] = []
        self.client: httpx.AsyncClient | None = None
        self.owned: set[asyncio.Task] = set()
        self.gates = {stage: asyncio.Lock() for stage in ("stt", "llm", "tts")}
        self.vad_model: ort.InferenceSession | None = None
        self.voice: Kokoro | None = None
        self.whisper = f"http://127.0.0.1:{settings.whisper_port}"
        self.llama = f"http://127.0.0.1:{settings.llama_port}"

    async def start(self):
        start = time.monotonic()
        config = self.settings
        directory = config.models
        names = [
            config.whisper_model,
            "qwen2.5-1.5b-instruct-q4_k_m.gguf",
            "silero_vad.onnx",
            "kokoro-v1.0.int8.onnx",
            "voices-v1.0.bin",
        ]
        absent = [name for name in names if not (directory / name).is_file()]
        if absent:
            raise RuntimeError(
                f"Missing local models in {directory}: {', '.join(absent)}. "
                "Run scripts/models.sh or set CHEFTALK_MODELS."
            )
        for name, port in (
            (config.whisper_server, config.whisper_port),
            (config.llama_server, config.llama_port),
        ):
            if not shutil.which(name):
                raise RuntimeError(f"Missing executable {name}. Install whisper.cpp and llama.cpp.")
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(("127.0.0.1", port))
                except OSError as error:
                    raise RuntimeError(
                        f"Local model port {port} is busy. Stop the other app or "
                        "configure CHEFTALK_WHISPER_PORT/CHEFTALK_LLAMA_PORT."
                    ) from error

        self.client = httpx.AsyncClient(
            timeout=25, trust_env=False, limits=httpx.Limits(max_connections=4)
        )
        try:
            await self._launch(
                config.whisper_server,
                self.whisper,
                "/",
                [
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(config.whisper_port),
                    "-t",
                    "4",
                    "-ng",
                    "-m",
                    str(directory / names[0]),
                    "-sns",
                    "-nf",
                    "-nlp",
                ],
            )
            await self._launch(
                config.llama_server,
                self.llama,
                "/health",
                [
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(config.llama_port),
                    "--parallel",
                    "1",
                    "--ctx-size",
                    "2048",
                    "--threads",
                    "4",
                    "--n-gpu-layers",
                    "99",
                    "--log-disable",
                    "--model",
                    str(directory / names[1]),
                ],
            )
            self.vad_model = await asyncio.to_thread(ort_session, directory / names[2], 1)
            session = await asyncio.to_thread(ort_session, directory / names[3], 2)
            self.voice = await asyncio.to_thread(
                Kokoro.from_session, session, str(directory / names[4])
            )
            if VOICE["voice"] not in self.voice.get_voices():
                raise RuntimeError("The configured voice is missing from voices-v1.0.bin.")
        except BaseException:
            await self.close()
            raise
        LOG.info(
            json.dumps(
                {
                    "event": "models_ready",
                    "server_ms": round(time.monotonic() * 1000),
                    "duration_ms": round((time.monotonic() - start) * 1000),
                    "child_pids": [process.pid for process in self.processes],
                }
            )
        )

    async def _launch(self, name: str, base: str, status: str, args: list[str]):
        assert self.client
        process = await asyncio.create_subprocess_exec(
            name,
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self.processes.append(process)
        async with asyncio.timeout(90):
            while process.returncode is None:
                with suppress(httpx.TransportError):
                    result = await self.client.get(base + status, timeout=1)
                    if result.is_success:
                        return
                await asyncio.sleep(0.2)
        raise RuntimeError(f"{name} exited during startup. Check the binary and local model files.")

    async def close(self):
        for process in self.processes:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
        for process in self.processes:
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        self.processes.clear()
        if self.client is not None:
            await self.client.aclose()
            self.client = None
        if self.owned:
            await asyncio.gather(*self.owned, return_exceptions=True)

    def vad(self) -> Callable[[bytes], float]:
        assert self.vad_model
        return Silero(self.vad_model)

    def _finished(self, task: asyncio.Task):
        self.owned.discard(task)
        if not task.cancelled():
            task.exception()

    async def _exclusive(self, stage: str, work, *, finish_on_cancel: bool = True):
        lock = self.gates[stage]
        try:
            await asyncio.wait_for(lock.acquire(), 3)
        except TimeoutError as error:
            raise ModelBusy(f"{stage} is still busy. Try the request again in a moment.") from error

        async def run():
            try:
                return await work()
            finally:
                lock.release()

        if not finish_on_cancel:
            return await run()
        task = asyncio.create_task(run())
        self.owned.add(task)
        task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    async def transcribe(self, pcm: bytes) -> str:
        async def request():
            assert self.client
            response = await self.client.post(
                self.whisper + "/inference",
                files={"file": ("utterance.wav", wave_bytes(pcm), "audio/wav")},
                data={"response_format": "verbose_json", "temperature": "0", "language": "en"},
            )
            response.raise_for_status()
            segments = response.json().get("segments") or []
            text = " ".join(
                item["text"]
                for item in segments
                if (item.get("avg_logprob") or 0) >= -1.05
                and (item.get("no_speech_prob") or 0) < 0.70
            )
            return usable_text(text)

        return await self._exclusive("stt", request)

    async def action(
        self, text: str, progress: Progress, catalog: dict[str, Recipe], history: Sequence[Exchange]
    ) -> Action:
        async def request():
            assert self.client
            state = progress.model_dump()
            state["recipes"] = {item.id: item.name for item in catalog.values()}
            recipe = catalog.get(progress.recipe_id or "")
            state["ingredients"] = [item.name for item in recipe.ingredients] if recipe else []
            state["recent"] = [
                {
                    "user": item.user[:120],
                    "ingredient": item.outcome.ingredient,
                    "query": item.outcome.query_tool,
                }
                for item in history[-3:]
            ]
            body = {
                "messages": [
                    {"role": "system", "content": PROMPT},
                    {"role": "user", "content": json.dumps({"state": state, "utterance": text})},
                ],
                "temperature": 0,
                "max_tokens": 85,
                "stream": True,
                "response_format": {"type": "json_object"},
            }
            parts: list[str] = []
            async with self.client.stream(
                "POST", self.llama + "/v1/chat/completions", json=body
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line == "data: [DONE]":
                        break
                    if line.startswith("data: "):
                        event = json.loads(line[6:])
                        parts.extend(
                            choice["delta"].get("content") or ""
                            for choice in event.get("choices", [])
                        )
            return parse_action("".join(parts))

        return await self._exclusive("llm", request, finish_on_cancel=False)

    async def synthesize(self, text: str) -> AsyncIterator[tuple[bytes, int]]:
        assert self.voice
        sent = False
        for spoken in speech_segments(text):
            samples, rate = await self._exclusive(
                "tts",
                lambda: asyncio.to_thread(
                    self.voice.create,
                    spoken,
                    **VOICE,
                ),
            )
            pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
            if pcm and 8000 <= rate <= 48000:
                pause = bytes(round(rate * 0.10) * 2) if sent else b""
                yield pause + pcm, rate
                sent = True


class FakeModels:
    """Offline test/development fallback. Audio capture works but STT is intentionally unavailable."""

    async def start(self):
        pass

    async def close(self):
        pass

    def vad(self):
        return lambda pcm: float(
            np.max(np.abs(np.frombuffer(pcm, dtype="<i2").astype(float))) > 700
        )

    async def transcribe(self, pcm: bytes) -> str:
        return ""

    async def action(self, text, progress, catalog, history) -> Action:
        return fake_action(text, progress)

    async def synthesize(self, text) -> AsyncIterator[tuple[bytes, int]]:
        await asyncio.sleep(0)
        tone = np.sin(np.arange(9600) * 2 * np.pi * 440 / 24000) * 2000
        yield tone.astype("<i2").tobytes(), 24000
