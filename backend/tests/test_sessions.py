import asyncio
import secrets
import sqlite3
import time
from dataclasses import replace

import pytest
from cheftalk.app import CAPTURE_QUEUE, Capture
from cheftalk.audio import CAPTURE, FRAME_BYTES, HEADER, MAGIC, RATE, VERSION
from cheftalk.config import Settings
from cheftalk.models import FakeModels
from cheftalk.recipes import IngredientQuery, Progress, Simple, Start, load_recipes
from cheftalk.session import MAX_OUTBOUND, ResumeError, Sessions
from cheftalk.store import Store


def setup(tmp_path, *, models=None, cls=Sessions):
    config = replace(
        Settings(), mode="fake", demo=True, tool_delay=0.035, database=tmp_path / "test.sqlite"
    )
    return cls(config, Store(config.database), load_recipes(config.recipes), models or FakeModels())


def drain(link):
    return [link.outbound.get_nowait() for _ in range(link.outbound.qsize())]


def events(packets, kind):
    return [p.body for p in packets if isinstance(p.body, dict) and p.body["type"] == kind]


def start(service, session, link):
    turn = service.begin(session, link, speech=False)
    assert turn
    service.commit(session, turn, Start(tool="start_recipe", recipe_id="pancakes"))
    return turn


@pytest.mark.parametrize("persist", [False, True])
async def test_reconnect_and_commit_idempotency(tmp_path, persist):
    service = setup(tmp_path)
    session, first_link, token = service.attach(None)
    start(service, session, first_link)
    if persist:
        service.memory(session, first_link, enabled=True)
    interrupted = service.begin(session, first_link, speech=False)
    service.disconnect(session, first_link)
    live, second_link, _ = service.attach(token)
    assert live.progress.step == 1
    next_step = Simple(tool="advance_step")
    assert service.commit(live, interrupted, next_step) is None
    committed = service.begin(live, second_link, speech=False)
    outcome, duplicate = service.commit(live, committed, next_step)
    assert outcome.progress.step == 2 and not duplicate
    service.disconnect(live, second_link)
    live, third_link, _ = service.attach(token)
    retried = service.begin(live, third_link, speech=False)
    retried.operation = committed.operation
    assert service.commit(live, retried, next_step) == (outcome, True)
    assert live.progress.step == 2
    service.store.close()

    restarted = setup(tmp_path)
    if persist:
        restored, link, _ = restarted.attach(token)
        assert restored.progress.step == 2
        retry = restarted.begin(restored, link, speech=False)
        retry.operation = committed.operation
        assert restarted.commit(restored, retry, next_step) == (outcome, True)
        assert restored.progress.step == 2
    else:
        with pytest.raises(ResumeError, match="unavailable"):
            restarted.attach(token)
    restarted.store.close()


async def test_clear_fences_pending_actions_and_deletes_checkpoint(tmp_path):
    service = setup(tmp_path)
    session, link, token = service.attach(None)
    start(service, session, link)
    service.memory(session, link, enabled=True)
    preparing = service.begin(session, link, speech=False)
    service.memory(session, link, clear=True)
    assert service.commit(session, preparing, Simple(tool="advance_step")) is None
    assert session.progress == Progress()
    assert not session.remembered
    assert service.store.load(session.key, 0) is None
    assert service.store.db.execute("SELECT COUNT(*) FROM outcome").fetchone() == (0,)
    service.disconnect(session, link)
    assert service.attach(token)[0].progress == Progress()
    service.store.close()


async def test_withdrawal_preserves_live_step_and_handles_sqlite_write_failure(
    tmp_path, monkeypatch
):
    service = setup(tmp_path)
    session, link, _ = service.attach(None)
    start(service, session, link)
    service.memory(session, link, enabled=True)
    with monkeypatch.context() as patch:

        def broken(*args):
            raise sqlite3.OperationalError("simulated write failure")

        patch.setattr(service.store, "commit", broken)
        failed = service.begin(session, link, speech=False)
        await service.run(session, failed, None, None, Simple(tool="advance_step"))
        assert session.progress.step == 1
        assert "SQLite could not save" in events(drain(link), "notice")[-1]["message"]
    service.memory(session, link, enabled=False)
    assert session.progress.recipe_id == "pancakes"
    assert service.store.load(session.key, 0) is None
    service.store.close()


async def test_concurrent_attach_single_owner_invalid_and_expired_credentials(tmp_path):
    service = setup(tmp_path)
    session, initial, token = service.attach(None)
    old_turn = start(service, session, initial)

    async def reconnect():
        await asyncio.sleep(0)
        return service.attach(token)[1]

    second, third = await asyncio.gather(reconnect(), reconnect())
    assert initial.closed.is_set() and second.closed.is_set() and not third.closed.is_set()
    assert service.commit(session, old_turn, Simple(tool="advance_step")) is None
    service.disconnect(session, second)
    assert service.owns(session, third)
    with pytest.raises(ResumeError):
        service.attach(secrets.token_urlsafe(32))
    session.expires = int(time.time()) - 1
    with pytest.raises(ResumeError, match="expired"):
        service.attach(token)
    service.store.close()


class BaselineSessions(Sessions):
    """Test-only faulty recipient: a result is incorrectly tagged with the newer turn."""

    def tool_recipient(self, session, turn):
        return session.current


@pytest.mark.parametrize("baseline", [True, False], ids=["unsafe-baseline", "guarded"])
async def test_tool_completes_after_cancellation(tmp_path, baseline):
    service = setup(tmp_path, cls=BaselineSessions if baseline else Sessions)
    session, link, _ = service.attach(None)
    start(service, session, link)
    old = service.begin(session, link, speech=False)
    action = IngredientQuery(tool="lookup_substitute", ingredient="butter")
    service.submit(session, old, action=action)
    await asyncio.sleep(0)
    newer = service.begin(session, link, speech=True)
    await old.task
    packets = drain(link)
    assert events(packets, "stop")[0]["turn"] < newer.id
    assert any(r["record"]["event"] == "tool_started" for r in events(packets, "trace"))
    leaked = [p for p in packets if isinstance(p.body, bytes)]
    if baseline:
        assert len(leaked) == 5
        assert all(packet.turn == newer.id for packet in leaked)
        assert "neutral oil" in events(packets, "transcript")[0]["text"]
    else:
        assert not leaked
        assert not events(packets, "transcript")
        assert session.suppressed == 1
    service.store.close()


class SlowVoice(FakeModels):
    def __init__(self):
        self.begun = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def synthesize(self, text):
        yield b"\x01\x00" * 4, 24000
        self.begun.set()
        try:
            await asyncio.sleep(20)
        except asyncio.CancelledError:
            self.cancelled.set()
            return
        yield b"\x02\x00" * 4, 24000


async def test_replacement_after_tts_begins_and_end_cleanup(tmp_path):
    models = SlowVoice()
    service = setup(tmp_path, models=models)
    session, link, token = service.attach(None)
    old = service.begin(session, link, speech=False)
    service.submit(session, old, action=Start(tool="start_recipe", recipe_id="pancakes"))
    await asyncio.wait_for(models.begun.wait(), 2)
    new = service.begin(session, link, speech=True)
    assert not service.current(session, old) and service.current(session, new)
    await old.task
    assert models.cancelled.is_set()
    packets = drain(link)
    assert [p.turn for p in packets if isinstance(p.body, bytes)] == [old.id]
    assert not events(packets, "audio_end")
    assert session.progress.recipe_id == "pancakes"
    assert not session.history
    service.disconnect(session, link, end=True)
    assert session.link is None and session.current is None
    assert session.key not in service.sessions
    with pytest.raises(ResumeError):
        service.attach(token)
    service.store.close()


async def test_capture_queue_overflow_and_gap_reset_without_splice(tmp_path):
    service = setup(tmp_path)
    session, link, _ = service.attach(None)
    capture = Capture(service, session, link)

    def frame(seq):
        return HEADER.pack(MAGIC, VERSION, CAPTURE, link.generation, 0, 0, seq, RATE) + bytes(
            FRAME_BYTES
        )

    for sequence in range(CAPTURE_QUEUE):
        capture.receive(frame(sequence))
    assert capture.queue.full()
    capture.receive(frame(CAPTURE_QUEUE))
    assert capture.queue.empty()
    capture.receive(frame(23))
    capture.receive(frame(23))
    assert capture.queue.qsize() == 1
    capture.receive(frame(27))
    assert capture.queue.qsize() == 1
    assert capture.queue.get_nowait()[1].sequence == 27
    assert link.reset_capture == 2
    for _ in range(MAX_OUTBOUND + 1):
        link.send("notice", message="slow connection")
    assert link.close_code == 1013 and link.outbound.qsize() == MAX_OUTBOUND
    service.store.close()
