from typing import Annotated, Literal

from pydantic import Field, StringConstraints, TypeAdapter

from .recipes import Strict

Token = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]
Operation = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Counter = Annotated[int, Field(ge=0, le=2**32 - 1)]
MAX_CONTROL = 2048


class Hello(Strict):
    v: Literal[1]
    type: Literal["hello"]
    credential: Token | None = None


class Control(Strict):
    v: Literal[1]
    generation: Counter


class Flag(Control):
    type: Literal["mute", "remember"]
    enabled: bool


class TurnAck(Control):
    type: Literal["stopped", "played", "playback_failed"]
    turn: Counter
    utterance: Counter


class Command(Control):
    type: Literal["clear", "end", "gap", "drop"]


class RecipeCommand(Control):
    type: Literal["recipe_command"]
    command: Literal["repeat", "pause_recipe", "resume_recipe"]


class Retry(Control):
    type: Literal["retry"]
    operation: Operation


class FakeText(Control):
    type: Literal["test_text"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=480)]


class ClearInactive(Strict):
    credential: Token


CONTROL = TypeAdapter(
    Annotated[
        Flag | TurnAck | Command | RecipeCommand | Retry | FakeText,
        Field(discriminator="type"),
    ]
)
