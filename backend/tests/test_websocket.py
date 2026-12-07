import json
import struct
import time
from dataclasses import replace

import pytest
from cheftalk.app import create_app
from cheftalk.audio import CAPTURE, HEADER, MAGIC, RATE, VERSION, WINDOW
from cheftalk.config import Settings
from cheftalk.models import FakeModels
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ORIGIN = {"origin": "http://127.0.0.1:8000"}


class AudioFixture(FakeModels):
    def __init__(self):
        self.transcripts = iter(["Start the pancake recipe.", "Wait, skip to step two."])

    async def transcribe(self, pcm):
        assert len(pcm) >= WINDOW * 2 * 5
        return next(self.transcripts)


def receive_until(ws, kind, predicate=lambda event: True):
    for _ in range(120):
        packet = ws.receive()
        if packet["type"] == "websocket.close":
            raise WebSocketDisconnect(packet["code"])
        if "text" not in packet:
            continue
        value = json.loads(packet["text"])
        if value["type"] == kind and predicate(value):
            return value
    pytest.fail(f"Event {kind} never arrived")


def send(ws, ready, kind, **fields):
    ws.send_json({"v": 1, "generation": ready["generation"], "type": kind, **fields})


def speech(ws, ready, start_sequence):
    # Deterministic high / low amplitude fake VAD, through production binary capture and assembly.
    samples = [1200] * 9 + [0] * 18
    for seq, level in enumerate(samples, start_sequence):
        header = HEADER.pack(MAGIC, VERSION, CAPTURE, ready["generation"], 0, 0, seq, RATE)
        ws.send_bytes(header + struct.pack("<h", level) * WINDOW)
        time.sleep(0.002)
    return start_sequence + len(samples)


def test_audio_to_tools_cancel_and_restore(tmp_path):
    settings = replace(
        Settings(), mode="fake", demo=True, tool_delay=0.16, database=tmp_path / "ws.sqlite"
    )
    with TestClient(create_app(settings, AudioFixture())) as client:
        with client.websocket_connect("/api/voice", headers=ORIGIN) as ws:
            ws.send_json({"v": 1, "type": "hello"})
            ready = receive_until(ws, "ready")
            seq = speech(ws, ready, 0)
            assert receive_until(ws, "state")["state"]["step"] == 1
            send(ws, ready, "remember", enabled=True)
            assert receive_until(ws, "state")["remembered"]
            send(ws, ready, "test_text", text="What can I use instead of butter?")
            receive_until(ws, "trace", lambda e: e["record"]["event"] == "tool_started")
            speech(ws, ready, seq)
            assert receive_until(ws, "state")["state"]["step"] == 2
            assert receive_until(
                ws, "trace", lambda e: e["record"]["event"] == "stale_tool_suppressed"
            )
            send(ws, ready, "drop")
            with pytest.raises(WebSocketDisconnect) as dropped:
                receive_until(ws, "unused")
            assert dropped.value.code == 4010
        with client.websocket_connect("/api/voice", headers=ORIGIN) as ws:
            ws.send_json({"v": 1, "type": "hello", "credential": ready["credential"]})
            restored = receive_until(ws, "ready")
            assert restored["state"]["step"] == 2 and restored["remembered"]
            assert restored["generation"] != ready["generation"]
            send(ws, ready, "end")
            with pytest.raises(WebSocketDisconnect) as outdated:
                receive_until(ws, "unused")
            assert outdated.value.code == 1008


def test_origin_disabled_controls_and_explicit_end(tmp_path):
    settings = replace(
        Settings(), mode="local", demo=False, database=tmp_path / "restricted.sqlite"
    )
    with TestClient(create_app(settings, FakeModels())) as client:
        with pytest.raises(WebSocketDisconnect) as wrong_origin:
            with client.websocket_connect("/api/voice", headers={"origin": "https://example.com"}):
                pass
        assert wrong_origin.value.code == 1008
        with client.websocket_connect("/api/voice", headers=ORIGIN) as ws:
            ws.send_json({"v": 1, "type": "hello"})
            info = receive_until(ws, "ready")
            send(ws, info, "test_text", text="start pancakes")
            with pytest.raises(WebSocketDisconnect) as forbidden:
                receive_until(ws, "unused")
            assert forbidden.value.code == 1008
        with client.websocket_connect("/api/voice", headers=ORIGIN) as ws:
            ws.send_json({"v": 1, "type": "hello", "credential": info["credential"]})
            info = receive_until(ws, "ready")
            send(ws, info, "end")
        with client.websocket_connect("/api/voice", headers=ORIGIN) as ws:
            ws.send_json({"v": 1, "type": "hello", "credential": info["credential"]})
            assert "unavailable" in receive_until(ws, "resume_failed")["message"]
