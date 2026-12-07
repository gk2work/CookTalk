import io
import math
import struct
import wave
from collections import deque
from dataclasses import dataclass
from typing import Literal

RATE = 16_000
WINDOW = 512
FRAME_BYTES = WINDOW * 2
HEADER = struct.Struct("<2sBBIIIII")
MAGIC = b"CT"
VERSION = 1
CAPTURE = 1
PLAYBACK = 2
MAX_AUDIO = 4096
MAX_WIRE = HEADER.size + MAX_AUDIO
MAX_SEQUENCE = 2**32 - 1


@dataclass(frozen=True)
class Frame:
    generation: int
    turn: int
    utterance: int
    sequence: int
    rate: int
    pcm: bytes


def capture_frame(data: bytes, generation: int) -> Frame:
    if len(data) != HEADER.size + FRAME_BYTES:
        raise ValueError("Invalid capture frame length")
    magic, version, kind, gen, turn, utterance, seq, rate = HEADER.unpack_from(data)
    if (magic, version, kind, gen, turn, utterance, rate) != (
        MAGIC,
        VERSION,
        CAPTURE,
        generation,
        0,
        0,
        RATE,
    ):
        raise ValueError("Invalid capture frame header")
    return Frame(gen, turn, utterance, seq, rate, data[HEADER.size :])


def playback_frame(frame: Frame) -> bytes:
    if not 0 < len(frame.pcm) <= MAX_AUDIO or len(frame.pcm) % 2:
        raise ValueError("Invalid playback PCM length")
    return (
        HEADER.pack(
            MAGIC,
            VERSION,
            PLAYBACK,
            frame.generation,
            frame.turn,
            frame.utterance,
            frame.sequence,
            frame.rate,
        )
        + frame.pcm
    )


def wave_bytes(pcm: bytes, rate: int = RATE) -> bytes:
    data = io.BytesIO()
    with wave.open(data, "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    return data.getvalue()


@dataclass(frozen=True)
class VadEvent:
    kind: Literal["start", "end", "short", "too_long"]
    pcm: bytes = b""
    onset_sequence: int = 0
    last_voice_sequence: int = 0


class Utterances:
    """Consumes exactly one model window per call. A gap must reset the model and this state."""

    def __init__(self, onset: float, release: float, endpoint_ms: int):
        self.onset = onset
        self.release = release
        self.end_windows = math.ceil(endpoint_ms / 32)
        self.pre_roll: deque[bytes] = deque(maxlen=8)
        self.frames: list[bytes] = []
        self.reset()

    def reset(self):
        self.pre_roll.clear()
        self.frames.clear()
        self.consecutive = self.voice_windows = self.silent_windows = 0
        self.first_voice = self.last_voice = 0
        self.draining = False

    def feed(self, pcm: bytes, probability: float, sequence: int) -> VadEvent | None:
        if self.draining:
            self.silent_windows = 0 if probability >= self.release else self.silent_windows + 1
            if self.silent_windows >= self.end_windows:
                self.reset()
            return None
        if not self.frames:
            self.pre_roll.append(pcm)
            if probability < self.onset:
                self.consecutive = 0
                return None
            if self.consecutive == 0:
                self.first_voice = sequence
            self.consecutive += 1
            if self.consecutive < 2:
                return None
            self.frames.extend(self.pre_roll)
            self.voice_windows = self.consecutive
            self.last_voice = sequence
            return VadEvent("start", onset_sequence=self.first_voice)

        self.frames.append(pcm)
        if probability >= self.release:
            self.voice_windows += 1
            self.last_voice = sequence
            self.silent_windows = 0
        else:
            self.silent_windows += 1
        if self.silent_windows >= self.end_windows:
            # Keep 128 ms of post-roll and retain the most recent silence for the next onset.
            tail = list(self.frames[-8:])
            spoken = self.frames[: len(self.frames) - max(0, self.end_windows - 4)]
            event = VadEvent(
                "end" if self.voice_windows >= 5 else "short",
                b"".join(spoken),
                self.first_voice,
                self.last_voice,
            )
            self.reset()
            self.pre_roll.extend(tail)
            return event
        if len(self.frames) >= 375:
            self.reset()
            self.draining = True
            return VadEvent("too_long")
        return None
