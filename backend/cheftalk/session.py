import asyncio
import hashlib
import json
import logging
import secrets
import sqlite3
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field

from .audio import MAX_AUDIO, Frame, playback_frame
from .config import Settings
from .dialogue import Exchange, verified
from .models import ModelBusy
from .recipes import MUTATIONS, Action, Outcome, Progress, Receipt, Recipe, apply_action, snapshot
from .store import Store

LOG = logging.getLogger("cheftalk")
MAX_OUTBOUND = 48
MAX_SESSIONS = 32


def now_ms() -> int:
    return round(time.monotonic() * 1000)


def credential_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class ResumeError(ValueError):
    pass


@dataclass(frozen=True)
class Packet:
    body: dict | bytes
    turn: int | None = None


@dataclass
class Link:
    generation: int
    outbound: asyncio.Queue[Packet] = field(default_factory=lambda: asyncio.Queue(MAX_OUTBOUND))
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    close_code: int = 1000
    muted: bool = False
    reset_capture: int = 0

    def close(self, code=1000):
        self.close_code = code
        self.closed.set()

    def send(self, kind: str, *, fence: int | None = None, **fields):
        if self.closed.is_set():
            return
        try:
            self.outbound.put_nowait(
                Packet(
                    {"v": 1, "type": kind, "generation": self.generation, **fields},
                    fence,
                )
            )
        except asyncio.QueueFull:
            self.close(1013)


@dataclass
class Turn:
    id: int
    utterance: int
    link: Link
    operation: str = field(default_factory=lambda: uuid.uuid4().hex)
    task: asyncio.Task | None = None
    exchange: Exchange | None = None
    queued_end: bool = False
    first_audio_at: int | None = None


@dataclass
class Session:
    key: str
    expires: int
    progress: Progress = field(default_factory=Progress)
    remembered: bool = False
    link: Link | None = None
    current: Turn | None = None
    turn_count: int = 0
    history: deque[Exchange] = field(default_factory=lambda: deque(maxlen=4))
    outcomes: OrderedDict[str, Receipt] = field(default_factory=OrderedDict)
    delays: set[asyncio.Task] = field(default_factory=set)
    last_stop: tuple[int, int, int] | None = None
    suppressed: int = 0


class Sessions:
    def __init__(self, settings: Settings, store: Store, catalog: dict[str, Recipe], models):
        self.settings = settings
        self.store = store
        self.catalog = catalog
        self.models = models
        self.sessions: dict[str, Session] = {}
        self.generation = secrets.randbelow(2**30)
        self.tasks: set[asyncio.Task] = set()

    def trace(self, session: Session, event: str, turn: Turn | None = None, **fields):
        link = turn.link if turn else session.link
        record = {
            "event": event,
            "server_ms": now_ms(),
            "generation": link.generation if link else 0,
            "turn": turn.id if turn else 0,
            "utterance": turn.utterance if turn else 0,
            **fields,
        }
        LOG.info(json.dumps(record, separators=(",", ":")))
        if session.link:
            session.link.send("trace", record=record)

    def attach(self, credential: str | None) -> tuple[Session, Link, str]:
        now = int(time.time())
        for key, session in list(self.sessions.items()):
            if session.expires <= now and session.link is None:
                self.sessions.pop(key)
        self.store.prune(now)

        token = credential or secrets.token_urlsafe(32)
        key = credential_hash(token)
        session = self.sessions.get(key)
        recovery = "new"
        if session:
            if session.expires <= now:
                raise ResumeError("This resume credential expired. Start a new session.")
            recovery = "live"
        elif credential:
            saved = self.store.load(key, now)
            if not saved:
                raise ResumeError(
                    "Previous progress is unavailable. Session-only progress is lost "
                    "when the backend restarts or the credential expires."
                )
            progress, expires = saved
            recipe = self.catalog.get(progress.recipe_id or "")
            if progress.recipe_id and (not recipe or progress.step > len(recipe.steps)):
                raise ResumeError(
                    "Saved progress refers to a recipe or step that is no longer available."
                )
            session = Session(
                key, expires, progress, True, outcomes=OrderedDict(self.store.recent_outcomes(key))
            )
            recovery = "saved"
        else:
            session = Session(key, now + self.settings.ttl)
        if key not in self.sessions and len(self.sessions) >= MAX_SESSIONS:
            spare = next(
                (entry.key for entry in self.sessions.values() if entry.link is None), None
            )
            if spare is None:
                raise ResumeError("Too many open cooking sessions. Close another tab and retry.")
            self.sessions.pop(spare)
        self.sessions[key] = session

        if session.link:
            self.invalidate(session, "replaced")
            session.link.close(4001)
        self.generation += 1
        link = session.link = Link(self.generation)
        link.send(
            "ready",
            credential=token,
            recovery=recovery,
            remembered=session.remembered,
            state=snapshot(session.progress, self.catalog),
            mode=self.settings.mode,
            demo=self.settings.demo,
            suppressed=session.suppressed,
            recipes=[item.name for item in self.catalog.values()],
        )
        self.trace(
            session,
            "checkpoint_restored" if credential else "session_ready",
            recovery=recovery,
            remembered=session.remembered,
        )
        return session, link, token

    def owns(self, session: Session, link: Link) -> bool:
        return session.link is link and not link.closed.is_set()

    def current(self, session: Session, turn: Turn) -> bool:
        return (
            self.owns(session, turn.link)
            and session.current is turn
            and session.expires > int(time.time())
        )

    def disconnect(self, session: Session, link: Link, end: bool = False):
        if session.link is not link:
            return
        self.invalidate(session, "session_ended" if end else "transport_lost")
        session.link = None
        if end:
            session.history.clear()
        if end or session.expires <= int(time.time()):
            self.sessions.pop(session.key, None)

    def invalidate(self, session: Session, reason: str):
        turn = session.current
        if turn is None:
            return
        session.current = None
        if turn.task and not turn.task.done():
            turn.task.cancel()
        when = now_ms()
        session.last_stop = (turn.id, turn.utterance, when)
        turn.link.send("stop", turn=turn.id, utterance=turn.utterance, reason=reason)
        self.trace(session, "turn_invalidated", turn, reason=reason)

    def reset(self, session: Session, link: Link, reason: str, *, interrupt: bool = True):
        link.reset_capture += 1
        if interrupt:
            self.invalidate(session, reason)
        if reason in {"frame_gap", "capture_overflow"}:
            self.trace(session, "capture_reset", reason=reason)
            link.send(
                "notice", message="Some microphone audio was dropped. Please repeat the request."
            )
            if session.current is None:
                link.send("status", status="listening")

    def begin(
        self, session: Session, link: Link, *, speech: bool, onset_frames: int = 0
    ) -> Turn | None:
        if not self.owns(session, link):
            return None
        if session.expires <= int(time.time()):
            link.send("notice", message="This session expired. End it and start a new session.")
            return None
        self.invalidate(session, "barge_in" if speech else "new_request")
        session.turn_count += 1
        turn = session.current = Turn(session.turn_count, session.turn_count, link)
        link.send(
            "turn",
            turn=turn.id,
            utterance=turn.utterance,
            operation=turn.operation,
            status="hearing" if speech else "thinking",
        )
        if speech:
            self.trace(session, "vad_start", turn, candidate_to_detection_ms=onset_frames * 32)
        return turn

    def submit(
        self,
        session: Session,
        turn: Turn,
        *,
        pcm: bytes | None = None,
        text: str | None = None,
        action: Action | None = None,
    ):
        if not self.current(session, turn) or turn.task:
            return
        turn.task = asyncio.create_task(self.run(session, turn, pcm, text, action))
        self.tasks.add(turn.task)
        turn.task.add_done_callback(self.tasks.discard)

    def state(self, session: Session, link: Link):
        link.send(
            "state", state=snapshot(session.progress, self.catalog), remembered=session.remembered
        )

    def memory(self, session: Session, link: Link, *, enabled: bool = False, clear: bool = False):
        self.reset(session, link, "memory_changed")
        session.history.clear()
        if enabled and not clear:
            self.store.save(
                session.key,
                session.expires,
                int(time.time()),
                session.progress,
                dict(session.outcomes),
            )
        else:
            self.store.delete(session.key)
        session.remembered = enabled and not clear
        if clear:
            session.progress = Progress()
            session.outcomes.clear()
        self.state(session, link)
        link.send("status", status="listening")
        link.send(
            "notice",
            message=(
                "Cleared recipe progress and turned off remembering."
                if clear
                else "Recipe progress is saved on this computer."
                if enabled
                else "Saved progress was deleted. This session keeps its current step."
            ),
        )
        self.trace(session, "memory_cleared" if clear else "consent_changed", enabled=enabled)

    def clear_inactive(self, token: str):
        key = credential_hash(token)
        session = self.sessions.get(key)
        if session and session.link:
            self.memory(session, session.link, clear=True)
            return
        self.store.delete(key)
        self.sessions.pop(key, None)

    def outcome(self, session: Session, operation: str) -> Outcome | None:
        receipt = (
            self.store.get_outcome(session.key, operation)
            if session.remembered
            else session.outcomes.get(operation)
        )
        return receipt.outcome(self.catalog) if receipt else None

    def commit(self, session: Session, turn: Turn, action: Action) -> tuple[Outcome, bool] | None:
        # Cooperative event-loop serialization. No await from fence through SQLite COMMIT
        # and the in-memory swap. Every mutation, consent change and attachment uses this lane.
        if not self.current(session, turn):
            return None
        leading = self.outcome(session, turn.operation)
        if leading is not None:
            return leading, True
        outcome = apply_action(action, session.progress, self.catalog)
        if action.tool not in MUTATIONS:
            return outcome, False
        receipt = Receipt(action=action, before=session.progress, after=outcome.progress)
        if session.remembered:
            recorded = self.store.commit(
                session.key, session.expires, int(time.time()), turn.operation, receipt
            )
            if recorded != receipt:
                return recorded.outcome(self.catalog), True
        session.outcomes[turn.operation] = receipt
        if len(session.outcomes) > 32:
            session.outcomes.popitem(last=False)
        if session.progress.recipe_id != outcome.progress.recipe_id:
            session.history.clear()
        session.progress = outcome.progress
        self.state(session, turn.link)
        turn.link.send(
            "committed", operation=turn.operation, turn=turn.id, utterance=turn.utterance
        )
        self.trace(session, "action_committed", turn, tool=action.tool)
        return outcome, False

    async def delayed(self, session: Session, turn: Turn, action: Action) -> Outcome:
        if len(session.delays) >= 2:
            raise ModelBusy(
                "A substitution lookup is still finishing. Please try again in a moment."
            )
        old_progress = session.progress

        async def lookup():
            await asyncio.sleep(self.settings.tool_delay)
            return apply_action(action, old_progress, self.catalog)

        running = asyncio.create_task(lookup())
        session.delays.add(running)
        running.add_done_callback(session.delays.discard)
        self.trace(session, "tool_started", turn, delay_ms=round(self.settings.tool_delay * 1000))
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            # Demo deliberately models a read-only operation that completes after cancellation.
            # Its successful result goes through precisely the same turn fence.
            return await running

    def tool_recipient(self, session: Session, turn: Turn) -> Turn | None:
        if self.current(session, turn):
            return turn
        session.suppressed += 1
        self.trace(session, "stale_tool_suppressed", turn, suppressed=session.suppressed)
        return None

    async def run(
        self,
        session: Session,
        turn: Turn,
        pcm: bytes | None,
        text: str | None,
        action: Action | None,
    ):
        link = turn.link
        stage = "transcription"
        try:
            async with asyncio.timeout(28):
                if pcm is not None:
                    link.send("status", status="transcribing")
                    self.trace(session, "stt_started", turn)
                    text = await self.models.transcribe(pcm)
                    if not self.current(session, turn):
                        return
                    self.trace(session, "stt_finished", turn, usable=bool(text))
                    if not text:
                        self.finish_without_reply(
                            session, turn, "I couldn't hear a clear request. Try again."
                        )
                        return
                if text:
                    link.send(
                        "transcript",
                        fence=turn.id,
                        turn=turn.id,
                        utterance=turn.utterance,
                        role="user",
                        text=text,
                    )
                if action is None:
                    assert text
                    stage = "understanding"
                    link.send("status", status="thinking")
                    context: Sequence[Exchange] = tuple(session.history)
                    proposed = await self.models.action(
                        text, session.progress, self.catalog, context
                    )
                    if not self.current(session, turn):
                        return
                    action = verified(proposed, text, session.progress, self.catalog, context)
                    self.trace(session, "intent_selected", turn, tool=action.tool)
                stage = "recipe"
                if (
                    action.tool == "lookup_substitute"
                    and self.settings.demo
                    and session.progress.recipe_id
                ):
                    link.send("status", status="looking up")
                    outcome = await self.delayed(session, turn, action)
                    recipient = self.tool_recipient(session, turn)
                    if recipient is None:
                        return
                    turn = recipient
                    self.trace(session, "tool_finished", turn)
                else:
                    resolved = self.commit(session, turn, action)
                    if resolved is None:
                        return
                    outcome, _ = resolved
                stage = "speech playback"
                await self.respond(session, turn, text or "", outcome)
        except asyncio.CancelledError:
            raise
        except sqlite3.Error:
            self.finish_without_reply(
                session,
                turn,
                "SQLite could not save this action. "
                "Check disk space and database permissions, then retry.",
            )
        except ModelBusy as error:
            self.finish_without_reply(session, turn, str(error))
        except TimeoutError:
            self.finish_without_reply(session, turn, f"Local {stage} timed out. Please try again.")
        except Exception as error:
            self.trace(session, "stage_failed", turn, stage=stage, error=type(error).__name__)
            self.finish_without_reply(
                session,
                turn,
                f"Local {stage} failed. Retry the request. "
                "If it keeps failing, restart the model backend.",
            )

    async def respond(self, session: Session, turn: Turn, text: str, outcome: Outcome):
        if not self.current(session, turn):
            return
        link = turn.link
        link.send(
            "transcript",
            fence=turn.id,
            turn=turn.id,
            utterance=turn.utterance,
            role="assistant",
            text=outcome.text,
        )
        turn.exchange = Exchange(text, outcome)
        seq = 0
        async for pcm, rate in self.models.synthesize(outcome.text):
            if not self.current(session, turn):
                return
            if seq == 0:
                self.trace(session, "first_audio_produced", turn, rate=rate)
                link.send("status", status="speaking")
                turn.first_audio_at = now_ms()
            for offset in range(0, len(pcm), MAX_AUDIO):
                if not self.current(session, turn):
                    return
                wire = playback_frame(
                    Frame(
                        link.generation,
                        turn.id,
                        turn.utterance,
                        seq,
                        rate,
                        pcm[offset : offset + MAX_AUDIO],
                    )
                )
                try:
                    await asyncio.wait_for(link.outbound.put(Packet(wire, turn.id)), 1)
                except TimeoutError:
                    link.close(1013)
                    return
                seq += 1
        if not self.current(session, turn):
            return
        if seq == 0:
            self.finish_without_reply(session, turn, "Speech synthesis returned no audio.")
            return
        turn.queued_end = True
        link.send("audio_end", fence=turn.id, turn=turn.id, utterance=turn.utterance, chunks=seq)

    def finish_without_reply(self, session: Session, turn: Turn, message: str):
        if not self.current(session, turn):
            return
        link = turn.link
        if turn.exchange:
            link.send("stop", turn=turn.id, utterance=turn.utterance, reason="reply_failed")
        session.current = None
        link.send("notice", message=message)
        link.send("status", status="listening")

    def played(self, session: Session, link: Link, turn_id: int, utterance: int, completed: bool):
        turn = session.current
        if not turn or turn.link is not link or (turn.id, turn.utterance) != (turn_id, utterance):
            return
        if completed and (not turn.queued_end or not turn.exchange):
            return
        if completed:
            session.history.append(turn.exchange)
        elif turn.task and not turn.task.done():
            turn.task.cancel()
        session.current = None
        link.send("status", status="listening")
        self.trace(session, "reply_played" if completed else "playback_failed", turn)

    def stopped(self, session: Session, turn: int, utterance: int):
        if session.last_stop and session.last_stop[:2] == (turn, utterance):
            self.trace(
                session,
                "stop_ack",
                acknowledged_turn=turn,
                acknowledged_utterance=utterance,
                stop_round_trip_ms=now_ms() - session.last_stop[2],
            )
            session.last_stop = None

    async def close(self):
        for session in list(self.sessions.values()):
            if session.link:
                self.disconnect(session, session.link)
        if self.tasks:
            with suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), 16)
