from pathlib import Path

import pytest
from cheftalk.audio import (
    CAPTURE,
    FRAME_BYTES,
    HEADER,
    MAGIC,
    RATE,
    VERSION,
    Frame,
    Utterances,
    capture_frame,
    playback_frame,
)
from cheftalk.dialogue import Exchange, parse_action, step_reference, verified
from cheftalk.models import speech_segments
from cheftalk.recipes import (
    Ingredient,
    IngredientQuery,
    Jump,
    Progress,
    Simple,
    Start,
    apply_action,
    ingredient_for,
    load_recipes,
)

DATA = Path(__file__).parents[1] / "cheftalk/data/recipes.json"


@pytest.fixture
def catalog():
    return load_recipes(DATA)


def test_steps_and_pause(catalog):
    def run(action, state):
        return apply_action(action, state, catalog)

    empty = Progress()
    assert "haven't started a recipe" in run(Simple(tool="advance_step"), empty).text
    first = run(Start(tool="start_recipe", recipe_id="pancakes"), empty).progress
    assert first.step == 1
    assert "first step" in run(Simple(tool="go_back_one_step"), first).text
    assert run(Jump(tool="go_to_step", step_number=0), first).progress == first
    assert run(Jump(tool="go_to_step", step_number=7), first).progress == first
    second = run(Simple(tool="advance_step"), first).progress
    assert second.step == 2
    assert run(Simple(tool="repeat"), second).progress == second
    assert run(Start(tool="start_recipe", recipe_id="pancakes"), second).progress == second
    last = run(Jump(tool="go_to_step", step_number=4), second).progress
    assert "last step" in run(Simple(tool="advance_step"), last).text
    paused = run(Simple(tool="pause_recipe"), last).progress
    assert paused.paused
    assert run(Simple(tool="go_back_one_step"), paused).progress == paused
    assert not run(Simple(tool="resume_recipe"), paused).progress.paused
    assert run(Start(tool="start_recipe", recipe_id="oatmeal"), paused).progress == Progress(
        recipe_id="oatmeal",
    )
    assert (
        "don't have that recipe" in run(Start(tool="start_recipe", recipe_id="bogus"), first).text
    )


@pytest.mark.parametrize(
    "raw",
    [
        '{"tool":"shell","command":"ls"}',
        '{"tool":"go_to_step","step_number":"2"}',
        '{"tool":"advance_step","x":3}',
        '{"tool":"advance_step"} extra',
        '{"tool":',
        '{"tool":"go_to_step","step_number":true}',
    ],
)
def test_model_output_rejects_invalid_shapes(raw):
    assert parse_action(raw).tool == "clarify"


def test_model_cannot_guess_references(catalog):
    state = Progress(recipe_id="pancakes", step=2)
    assert step_reference("Wait, go to step two.", 4) == 2
    assert step_reference("Skip to step 2 or step 3", 4) is None
    assert step_reference("Go to step -1", 4) == -1
    assert step_reference("Skip to the fourth step", 4) == 4
    jump = Jump(tool="go_to_step", step_number=2)
    assert verified(jump, "Go to that step", state, catalog, []).tool == "clarify"
    assert verified(jump, "What do I do next?", state, catalog, []).tool == "advance_step"
    assert (
        verified(
            Simple(tool="go_back_one_step"),
            "Pause. I'll be back in a minute.",
            state,
            catalog,
            [],
        ).tool
        == "pause_recipe"
    )
    assert (
        verified(
            Simple(tool="advance_step"),
            "Keep going from where we left off.",
            state,
            catalog,
            [],
        ).tool
        == "resume_recipe"
    )
    assert verified(jump, "Repeat step three", state, catalog, []).tool == "clarify"
    assert verified(jump, "Forget that, repeat step two", state, catalog, []).tool == "repeat"
    switch = Start(tool="start_recipe", recipe_id="oatmeal")
    assert verified(switch, "What about oatmeal?", state, catalog, []).tool == "confirm_switch"
    assert verified(switch, "Start French toast", state, catalog, []).tool == "clarify"
    assert verified(switch, "Switch to oatmeal", state, catalog, []) == switch
    proposed = IngredientQuery(tool="get_ingredient_amount", ingredient="butter")
    assert verified(proposed, "How much was it?", state, catalog, []).tool == "clarify"
    assert verified(proposed, "How much flour and butter?", state, catalog, []).tool == "clarify"
    prior = apply_action(
        IngredientQuery(tool="lookup_substitute", ingredient="butter"), state, catalog
    )
    result = verified(
        IngredientQuery(tool="get_ingredient_amount", ingredient="milk"),
        "What about milk?",
        state,
        catalog,
        [Exchange("Instead of butter?", prior)],
    )
    assert result.tool == "lookup_substitute"
    answer = apply_action(result, state, catalog).text
    assert "one cup of unsweetened oat drink" in answer


def test_unknown_and_ambiguous_ingredients(catalog):
    recipe = catalog["pancakes"]
    extra = Ingredient(name="bread flour", amount="2 cups", aliases=["flour"])
    ambiguous = recipe.model_copy(update={"ingredients": [*recipe.ingredients, extra]})
    assert ingredient_for(ambiguous, "flour").startswith("Which ingredient?")
    assert "couldn't find" in ingredient_for(recipe, "vanilla")


def test_conversation_grounds_acknowledgements_repeats_and_followups(catalog):
    state = Progress(recipe_id="pancakes", step=2)
    step = catalog["pancakes"].steps[1]
    repeat = apply_action(Simple(tool="repeat"), state, catalog)
    current = apply_action(Simple(tool="get_current_step"), state, catalog)
    assert repeat.text == f"Of course. {step.text}"
    assert current.text.startswith("We're on step 2.")
    assert repeat.progress == current.progress == state

    proposed = Simple(tool="advance_step")
    thanks = verified(proposed, "Thanks so much!", state, catalog, [])
    assert apply_action(thanks, state, catalog).text == "You're welcome!"
    assert thanks.tool == "thank"
    assert verified(proposed, "Okay, got it.", state, catalog, []).tool == "acknowledge"

    amount = IngredientQuery(tool="get_ingredient_amount", ingredient="flour")
    history = [Exchange("How much flour?", apply_action(amount, state, catalog))]
    assert verified(Simple(tool="clarify"), "And the milk?", state, catalog, history) == (
        IngredientQuery(tool="get_ingredient_amount", ingredient="milk")
    )
    assert verified(
        Simple(tool="clarify"), "How much was that again?", state, catalog, history
    ) == (IngredientQuery(tool="get_ingredient_amount", ingredient="all-purpose flour"))
    assert verified(amount, "And the milk?", state, catalog, []).tool == "clarify"


def test_kokoro_phrasing_keeps_the_short_lead_with_the_instruction():
    first = "Of course. You'll need ¼ teaspoon of salt."
    second = "Stir the mixture until the flour is moistened and there are still a few lumps."
    assert speech_segments(f"{first} {second}") == [
        "Of course. You'll need one quarter teaspoon of salt.",
        second,
    ]


def test_corrupt_recipe_catalog(tmp_path):
    path = tmp_path / "recipes.json"
    path.write_text('[{"id":"pancakes"}]')
    with pytest.raises(RuntimeError, match="Recipe catalog"):
        load_recipes(path)


def test_frame_round_trip_and_rejection():
    payload = bytes(FRAME_BYTES)
    wire = HEADER.pack(MAGIC, VERSION, CAPTURE, 17, 0, 0, 42, RATE) + payload
    assert capture_frame(wire, 17) == Frame(17, 0, 0, 42, RATE, payload)
    for bad in (wire[:-1], wire + b"x", b"NO" + wire[2:]):
        with pytest.raises(ValueError):
            capture_frame(bad, 17)
    with pytest.raises(ValueError):
        capture_frame(wire, 18)
    played = playback_frame(Frame(17, 11, 12, 3, 24000, b"\xfe\x7f"))
    assert HEADER.unpack_from(played) == (MAGIC, VERSION, 2, 17, 11, 12, 3, 24000)
    with pytest.raises(ValueError):
        playback_frame(Frame(17, 11, 12, 3, 24000, b"x"))


def test_vad_keeps_pre_roll_and_rejects_short_and_overlong_speech():
    a = Utterances(0.60, 0.36, 192)
    silence = bytes(FRAME_BYTES)
    speech = b"x" * FRAME_BYTES
    for index in range(7):
        assert a.feed(silence, 0.0, index) is None
    spoken = [a.feed(speech, 0.8, index) for index in range(7, 16)]
    assert spoken[1].kind == "start"
    assert spoken[1].onset_sequence == 7
    end = [a.feed(silence, 0.0, index) for index in range(16, 22)][-1]
    assert end.kind == "end"
    assert end.last_voice_sequence == 15
    assert end.pcm.startswith(silence)
    a.reset()
    for index in range(2):
        a.feed(speech, 0.8, index)
    assert [a.feed(silence, 0, index) for index in range(2, 8)][-1].kind == "short"
    a.reset()
    events = [a.feed(speech, 1.0, index) for index in range(420)]
    assert [event.kind for event in events if event] == ["start", "too_long"]
    assert len(a.frames) == 0
