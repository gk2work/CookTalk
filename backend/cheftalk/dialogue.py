import re
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import ValidationError

from .recipes import (
    ACTION,
    Action,
    IngredientQuery,
    Jump,
    Outcome,
    Progress,
    Recipe,
    Simple,
    Start,
    ingredient_for,
    mentions,
    normal,
)


@dataclass(frozen=True)
class Exchange:
    user: str
    outcome: Outcome


CLARIFY = Simple(tool="clarify")
SWITCH = Simple(tool="confirm_switch")
NUMBER_WORDS = dict(
    zip(
        (
            "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
            "sixteen seventeen eighteen nineteen twenty"
        ).split(),
        range(1, 21),
        strict=True,
    )
)
NUMBER_WORDS.update(
    first=1, second=2, third=3, fourth=4, fifth=5, last=-1, zero=0, too=2, to=2, **{"for": 4}
)

PROMPT = """You route an English cooking voice assistant. Return one JSON object only.
Choose one tool based on the latest utterance. Never invent references or output recipe facts.
Tools and fields:
start_recipe + recipe_id (known ID), go_to_step + step_number (integer),
get_ingredient_amount or lookup_substitute + ingredient (named ingredient from utterance or unambiguous context),
get_current_step, repeat, advance_step, go_back_one_step, pause_recipe, resume_recipe,
list_recipes, confirm_switch, clarify, outside, greet, thank, acknowledge. These simple tools take no extra fields.
Jump only to an explicitly numbered step. Requests for the next step use advance_step. Repeat is read-only. Choose start_recipe for an explicit request to switch to one named recipe, even when another is active.
Use confirm_switch only when a different recipe is mentioned without a clear request to switch.
Choose clarify for conflicting or
unclear commands. Follow an explicit correction such as 'forget that, repeat step two'.
When asked 'what about milk?' or 'and the milk?' continue the last completed ingredient question if available.
Greetings, thanks, and acknowledgements like 'got it' are read-only. They never advance a step.
For food safety, dietary guarantees, timers, or topics outside the listed commands choose outside.
Examples:
"what do I do next?" -> {"tool":"advance_step"}
"read that last part again" -> {"tool":"repeat"}
"never mind, go back one step" -> {"tool":"go_back_one_step"}
"keep going from where we left off" -> {"tool":"resume_recipe"}
"where were we?" -> {"tool":"get_current_step"}
"wait, skip to step two" -> {"tool":"go_to_step","step_number":2}
"forget that, repeat step two" -> {"tool":"repeat"}
"what can I use instead of butter?" -> {"tool":"lookup_substitute","ingredient":"butter"}
"how much flour did you say?" -> {"tool":"get_ingredient_amount","ingredient":"flour"}
"start the pancake recipe" -> {"tool":"start_recipe","recipe_id":"pancakes"}
"switch to cinnamon oatmeal" -> {"tool":"start_recipe","recipe_id":"oatmeal"}"""


def parse_action(data: str) -> Action:
    if len(data) > 1500:
        return CLARIFY
    try:
        return ACTION.validate_json(data)
    except ValidationError:
        return CLARIFY


def step_reference(text: str, count: int) -> int | None:
    words = re.findall(r"\bstep\s+(?:number\s+)?([a-z]+|-?\d+)", text.lower())
    numbers: set[int] = set()
    for word in words:
        if word.lstrip("-").isdigit():
            candidate = int(word)
        else:
            candidate = NUMBER_WORDS.get(word)
            if candidate == -1:
                candidate = count
        if candidate is not None:
            numbers.add(candidate)
    if re.search(r"\b(?:the )?(?:first|second|third|fourth|last) step\b", text.lower()):
        for word in re.findall(r"\b(first|second|third|fourth|last) step\b", text.lower()):
            numbers.add(count if word == "last" else NUMBER_WORDS[word])
    return next(iter(numbers)) if len(numbers) == 1 else None


def verified(
    action: Action,
    text: str,
    progress: Progress,
    catalog: dict[str, Recipe],
    history: Sequence[Exchange],
) -> Action:
    phrase = normal(text)
    if re.search(r"\b(?:allerg(?:y|ies|ic|en|ens)|anaphylaxis|celiac)\b", phrase):
        return Simple(tool="outside")
    recipe = catalog.get(progress.recipe_id or "")
    if re.fullmatch(r"(?:hi|hello|hey)(?: chef(?:talk)?)?", phrase):
        return Simple(tool="greet")
    if re.fullmatch(r"(?:thanks(?: so much)?|thank you(?: so much)?)(?: chef(?:talk)?)?", phrase):
        return Simple(tool="thank")
    if re.fullmatch(r"(?:ok(?:ay)?(?: got it)?|got it|sounds good|all right)", phrase):
        return Simple(tool="acknowledge")
    if phrase in {"what can i cook", "what can we make", "what recipes do you have"}:
        return Simple(tool="list_recipes")

    previous = history[-1].outcome if history else None
    follow_up = re.fullmatch(r"(?:(?:what|how) about|and) (?:the )?(.+)", phrase)
    if recipe and follow_up:
        ingredient = ingredient_for(recipe, follow_up[1])
        if not isinstance(ingredient, str):
            if previous and previous.progress.recipe_id == recipe.id and previous.query_tool:
                return IngredientQuery(tool=previous.query_tool, ingredient=ingredient.name)
            return CLARIFY
    if recipe and previous and previous.progress.recipe_id == recipe.id and previous.query_tool:
        if (
            previous.query_tool == "get_ingredient_amount"
            and previous.ingredient
            and re.fullmatch(
                r"how much(?: (?:was|of) (?:it|that))?(?: again)?",
                phrase,
            )
        ):
            return IngredientQuery(tool=previous.query_tool, ingredient=previous.ingredient)
    # These explicit controls must not be confused with relative step navigation.
    if re.match(r"^\s*(?:please\s+)?pause(?:[,.!?]|$)", text, flags=re.I) or re.fullmatch(
        r"(?:please )?pause (?:the recipe|cooking|for a minute|i ll be back in a minute)",
        phrase,
    ):
        return Simple(tool="pause_recipe")
    if re.fullmatch(
        r"(?:please )?(?:resume(?: the recipe| cooking)?|(?:keep going|continue) from where we left off)",
        phrase,
    ):
        return Simple(tool="resume_recipe")
    if re.fullmatch(
        r"(?:(?:ok|okay) )?(?:what do i do next|what s next|what is next|next step|go to the next step)",
        phrase,
    ):
        return Simple(tool="advance_step")
    if isinstance(action, Start) or action.tool == "confirm_switch":
        mentioned = [
            item.id
            for item in catalog.values()
            if any(mentions(text, alias) for alias in item.aliases)
        ]
        explicit = re.search(
            r"\b(?:start|switch to|change to|begin|let's make|can we make)\b", text.lower()
        )
        negated = re.search(
            r"\b(?:don't|do not|never)\s+(?:start|switch|change|begin|make)\b", text.lower()
        )
        if negated:
            return CLARIFY
        if re.search(r"\b(?:what if|should i|thinking about)\b", normal(text)):
            explicit = None
        if action.tool == "confirm_switch" and explicit and len(mentioned) == 1:
            return Start(tool="start_recipe", recipe_id=mentioned[0])
        if isinstance(action, Start):
            if mentioned != [action.recipe_id]:
                return CLARIFY
            if recipe and recipe.id != action.recipe_id and not explicit:
                return SWITCH
    if isinstance(action, Jump):
        number = step_reference(text, len(recipe.steps) if recipe else 0)
        if re.search(r"\b(repeat|reread|read .{0,30}again)\b", phrase):
            return Simple(tool="repeat") if number == progress.step else CLARIFY
        if number != action.step_number:
            return CLARIFY
    if action.tool in {"repeat", "get_current_step"} and recipe:
        number = step_reference(text, len(recipe.steps))
        if number is not None and number != progress.step:
            return CLARIFY
    if isinstance(action, IngredientQuery) and recipe:
        matches = [
            item.name
            for item in recipe.ingredients
            if any(mentions(text, alias) for alias in [item.name, *item.aliases])
        ]
        if len(matches) > 1:
            return CLARIFY
        grounded = ingredient_for(recipe, action.ingredient)
        if matches:
            reference = matches[0]
        elif isinstance(grounded, str) and mentions(text, action.ingredient):
            return action
        elif (
            previous
            and previous.query_tool == action.tool
            and re.search(r"\b(it|that|same)\b", phrase)
        ):
            reference = previous.ingredient
        else:
            return CLARIFY
        if isinstance(grounded, str) or grounded.name != reference:
            return CLARIFY
        return IngredientQuery(tool=action.tool, ingredient=grounded.name)
    return action


def fake_action(text: str, progress: Progress) -> Action:
    """Explicit deterministic development adapter. Real mode always runs Qwen."""
    clean = normal(text)
    if re.search(r"\b(start|switch|change|make|cook)\b", clean):
        for alias, recipe_id in (
            ("pancake", "pancakes"),
            ("pancakes", "pancakes"),
            ("oatmeal", "oatmeal"),
        ):
            if mentions(clean, alias):
                return Start(tool="start_recipe", recipe_id=recipe_id)
    if "substitute" in clean or "instead of" in clean:
        match = re.search(r"(?:instead of |substitute (?:for )?)([a-z -]+)", clean)
        return IngredientQuery(
            tool="lookup_substitute", ingredient=match.group(1) if match else "butter"
        )
    if "how much" in clean:
        return IngredientQuery(
            tool="get_ingredient_amount",
            ingredient=clean.split("how much ", 1)[-1].split(" did", 1)[0],
        )
    if "repeat" in clean or "again" in clean:
        return Simple(tool="repeat")
    number = step_reference(text, 4 if progress.recipe_id == "pancakes" else 3)
    if number is not None and any(word in clean for word in ["skip", "jump", "go to"]):
        return Jump(tool="go_to_step", step_number=number)
    for phrase, tool in (
        ("go back", "go_back_one_step"),
        ("pause", "pause_recipe"),
        ("resume", "resume_recipe"),
        ("keep going", "resume_recipe"),
        ("next", "advance_step"),
        ("where", "get_current_step"),
        ("what step", "get_current_step"),
        ("recipes", "list_recipes"),
    ):
        if mentions(clean, phrase):
            return Simple(tool=tool)
    return Simple(tool="outside")
