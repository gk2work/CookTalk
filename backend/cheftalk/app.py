import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError
from starlette.staticfiles import StaticFiles

from .audio import MAX_SEQUENCE, Frame, Utterances, capture_frame
from .config import ROOT, Settings
from .models import FakeModels, LocalModels, usable_text
from .recipes import Simple, load_recipes
from .session import Link, ResumeError, Session, Sessions, Turn
from .store import Store
from .wire import CONTROL, MAX_CONTROL, ClearInactive, Hello

CAPTURE_QUEUE = 20


class Capture:
    def __init__(self, service: Sessions, session: Session, link: Link):
        self.service = service
        self.session = session
        self.link = link
        self.queue: asyncio.Queue[tuple[int, Frame]] = asyncio.Queue(CAPTURE_QUEUE)
        self.sequence: int | None = None
        self.turn: Turn | None = None

    def reset(self, reason: str, *, announce: bool = False):
        while not self.queue.empty():
            self.queue.get_nowait()
        self.sequence = None
        active = self.turn is not None and self.session.current is self.turn
        if announce:
            self.service.reset(self.session, self.link, reason, interrupt=active)
        else:
            self.link.reset_capture += 1
            if active:
                self.service.invalidate(self.session, reason)
                self.link.send("status", status="listening")
        self.turn = None

    def receive(self, data: bytes):
        frame = capture_frame(data, self.link.generation)
        if self.link.muted:
            return
        if self.sequence is not None:
            expected = (self.sequence + 1) & MAX_SEQUENCE
            if frame.sequence == self.sequence or (frame.sequence < expected and expected != 0):
                return
            if frame.sequence != expected:
                self.reset("frame_gap", announce=True)
        if self.queue.full():
            self.reset("capture_overflow", announce=True)
            # Discard the overloaded frame too. The next packet starts a fresh buffer.
            return
        self.sequence = frame.sequence
        self.queue.put_nowait((self.link.reset_capture, frame))

    async def run(self):
        settings = self.service.settings
        utterances = Utterances(settings.onset, settings.release, settings.endpoint_ms)
        vad = self.service.models.vad()
        epoch = self.link.reset_capture
        while self.service.owns(self.session, self.link):
            frame_epoch, frame = await self.queue.get()
            if frame_epoch != self.link.reset_capture:
                continue
            if frame_epoch != epoch:
                vad = self.service.models.vad()
                utterances.reset()
                epoch = frame_epoch
                self.turn = None
            try:
                probability = await asyncio.to_thread(vad, frame.pcm)
            except Exception:
                self.reset("vad_failed")
                self.link.send(
                    "notice", message="Voice detection failed. Retry or restart the backend."
                )
                continue
            if epoch != self.link.reset_capture or not self.service.owns(self.session, self.link):
                continue
            event = utterances.feed(frame.pcm, probability, frame.sequence)
            if not event:
                continue
            if event.kind == "start":
                self.turn = self.service.begin(
                    self.session,
                    self.link,
                    speech=True,
                    onset_frames=frame.sequence - event.onset_sequence,
                )
                continue
            turn, self.turn = self.turn, None
            if turn is None or not self.service.current(self.session, turn):
                continue
            if event.kind == "end":
                self.service.trace(
                    self.session,
                    "vad_endpoint",
                    turn,
                    silence_proxy_ms=(frame.sequence - event.last_voice_sequence) * 32,
                    last_voice_sequence=event.last_voice_sequence,
                )
                self.service.submit(self.session, turn, pcm=event.pcm)
            else:
                self.service.finish_without_reply(
                    self.session,
                    turn,
                    "That request was too long. Try a shorter sentence."
                    if event.kind == "too_long"
                    else "I heard a short sound. Please repeat the request.",
                )


async def socket_sender(ws: WebSocket, service: Sessions, session: Session, link: Link):
    while service.owns(session, link):
        packet = await link.outbound.get()
        if not service.owns(session, link):
            return
        if packet.turn is not None and (not session.current or session.current.id != packet.turn):
            continue
        async with asyncio.timeout(2):
            if isinstance(packet.body, bytes):
                await ws.send_bytes(packet.body)
            else:
                await ws.send_json(packet.body)


async def socket_receiver(
    ws: WebSocket, service: Sessions, session: Session, link: Link, capture: Capture
):
    while service.owns(session, link):
        incoming = await ws.receive()
        if incoming["type"] == "websocket.disconnect":
            return
        if not service.owns(session, link):
            return
        try:
            if incoming.get("bytes") is not None:
                capture.receive(incoming["bytes"])
                continue
            raw = incoming.get("text") or ""
            if len(raw.encode("utf-8")) > MAX_CONTROL:
                raise ValueError("Oversized control message")
            event = CONTROL.validate_json(raw)
            if event.generation != link.generation:
                raise ValueError("Stale connection generation")
        except (ValidationError, ValueError):
            link.close(1008)
            return

        match event.type:
            case "end":
                service.disconnect(session, link, end=True)
                return
            case "mute":
                link.muted = event.enabled
                capture.reset("mic_muted" if link.muted else "mic_unmuted")
                link.send("mic", muted=link.muted)
            case "gap":
                capture.reset("frame_gap", announce=True)
            case "stopped":
                service.stopped(session, event.turn, event.utterance)
            case "played" | "playback_failed":
                service.played(session, link, event.turn, event.utterance, event.type == "played")
            case "remember" | "clear":
                capture.reset("memory_changed")
                try:
                    service.memory(
                        session,
                        link,
                        enabled=getattr(event, "enabled", False),
                        clear=event.type == "clear",
                    )
                except sqlite3.Error:
                    service.state(session, link)
                    link.send("status", status="listening")
                    link.send(
                        "notice",
                        message="Memory could not be changed. Check disk permissions and retry.",
                    )
            case "recipe_command":
                capture.reset("button_request")
                turn = service.begin(session, link, speech=False)
                if turn:
                    service.submit(session, turn, action=Simple(tool=event.command))
            case "retry":
                try:
                    outcome = service.outcome(session, event.operation)
                    link.send(
                        "retry_result",
                        operation=event.operation,
                        found=bool(outcome),
                        text=outcome.text if outcome else None,
                    )
                    service.state(session, link)
                    service.trace(session, "commit_retry", found=bool(outcome))
                except sqlite3.Error:
                    link.send(
                        "notice",
                        message="Couldn't check the previous action. Retry after checking SQLite.",
                    )
            case "drop":
                if not service.settings.demo:
                    link.close(1008)
                    return
                service.trace(session, "demo_transport_drop")
                link.close(4010)
                return
            case "test_text":
                if service.settings.mode != "fake":
                    link.close(1008)
                    return
                if text := usable_text(event.text):
                    turn = service.begin(session, link, speech=False)
                    if turn:
                        service.submit(session, turn, text=text)


def create_app(settings: Settings | None = None, model_override=None) -> FastAPI:
    config = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        catalog = load_recipes(config.recipes)
        store = Store(config.database)
        models = model_override or (LocalModels(config) if config.mode == "local" else FakeModels())
        service = app.state.service = Sessions(config, store, catalog, models)
        try:
            await models.start()
            yield
        finally:
            await service.close()
            await models.close()
            store.close()

    app = FastAPI(
        title="ChefTalk", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )

    @app.get("/api/health")
    async def health():
        return {"status": "ready", "mode": config.mode, "demo": config.demo}

    @app.post("/api/clear")
    async def clear(request: Request):
        if request.headers.get("origin") not in config.origins:
            raise HTTPException(403)
        if not request.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(415)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_CONTROL:
                raise HTTPException(413)
        try:
            body = ClearInactive.model_validate_json(bytes(data))
            app.state.service.clear_inactive(body.credential)
        except ValidationError as error:
            raise HTTPException(400, "Invalid credential") from error
        except sqlite3.Error as error:
            raise HTTPException(
                503, "Couldn't delete saved progress. Check SQLite permissions."
            ) from error
        return {"cleared": True}

    @app.websocket("/api/voice")
    async def voice(ws: WebSocket):
        if ws.headers.get("origin") not in config.origins:
            await ws.close(1008)
            return
        await ws.accept()
        service: Sessions = app.state.service
        try:
            async with asyncio.timeout(5):
                incoming = await ws.receive_text()
            if len(incoming.encode()) > MAX_CONTROL:
                raise ValueError
            hello = Hello.model_validate_json(incoming)
        except (
            ValidationError,
            ValueError,
            TypeError,
            KeyError,
            TimeoutError,
            WebSocketDisconnect,
        ):
            with suppress(RuntimeError, OSError):
                await ws.close(1008)
            return
        try:
            session, link, _ = service.attach(hello.credential)
        except ResumeError as error:
            await ws.send_json({"v": 1, "type": "resume_failed", "message": str(error)})
            await ws.close(4003)
            return
        except (sqlite3.Error, ValidationError):
            await ws.send_json(
                {
                    "v": 1,
                    "type": "notice",
                    "message": "Saved state could not be read. Check SQLite and retry.",
                }
            )
            await ws.close(1011)
            return
        capture = Capture(service, session, link)
        tasks = [
            asyncio.create_task(socket_sender(ws, service, session, link)),
            asyncio.create_task(socket_receiver(ws, service, session, link, capture)),
            asyncio.create_task(capture.run()),
            asyncio.create_task(link.closed.wait()),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            service.disconnect(session, link)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with suppress(RuntimeError, OSError, WebSocketDisconnect, TimeoutError):
                async with asyncio.timeout(1):
                    await ws.close(link.close_code)

    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    else:

        @app.get("/")
        async def missing_build():
            return PlainTextResponse("Build the client with npm --prefix frontend run build.", 503)

    return app


app = create_app()
