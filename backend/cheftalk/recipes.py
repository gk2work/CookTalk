import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

Label = Annotated[str, StringConstraints(min_length=1, max_length=100, strip_whitespace=True)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=480, strip_whitespace=True)]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Ingredient(Strict):
    name: Label
    amount: Label
    aliases: list[Label]


class Step(Strict):
    id: Slug
    title: Label
    text: Text


class Substitution(Strict):
    ingredient: Label
    text: Text


class Recipe(Strict):
    id: Slug
    name: Label
    aliases: list[Label]
    ingredients: list[Ingredient] = Field(min_length=1)
    steps: list[Step] = Field(min_length=1, max_length=20)
    substitutions: list[Substitution]

    @model_validator(mode="after")
    def verify_references(self):
        for items in (
            [step.id for step in self.steps],
            [ingredient.name for ingredient in self.ingredients],
            [sub.ingredient for sub in self.substitutions],
        ):
            if len(items) != len(set(items)):
                raise ValueError("Duplicate step, ingredient or substitution")
        if any(
            sub.ingredient not in {item.name for item in self.ingredients}
            for sub in self.substitutions
        ):
            raise ValueError("Substitution refers to a missing ingredient")
        return self


def load_recipes(path: Path) -> dict[str, Recipe]:
    try:
        records = TypeAdapter(list[Recipe]).validate_json(path.read_bytes())
        catalog = {recipe.id: recipe for recipe in records}
        if len(records) < 2 or len(catalog) != len(records):
            raise ValueError("Expected at least two distinct recipe IDs")
        return catalog
    except (ValueError, OSError) as error:
        raise RuntimeError(f"Recipe catalog {path} is invalid: {error}") from error


class Progress(Strict):
    recipe_id: Slug | None = None
    step: int = Field(default=1, ge=1, le=20)
    paused: bool = False


class Start(Strict):
    tool: Literal["start_recipe"]
    recipe_id: Slug


class Jump(Strict):
    tool: Literal["go_to_step"]
    step_number: int = Field(ge=-999, le=999)


class IngredientQuery(Strict):
    tool: Literal["get_ingredient_amount", "lookup_substitute"]
    ingredient: Label


class Simple(Strict):
    tool: Literal[
        "get_current_step",
        "repeat",
        "advance_step",
        "go_back_one_step",
        "pause_recipe",
        "resume_recipe",
        "clarify",
        "outside",
        "confirm_switch",
        "list_recipes",
        "greet",
        "thank",
        "acknowledge",
    ]


Action = Annotated[Start | Jump | IngredientQuery | Simple, Field(discriminator="tool")]
ACTION = TypeAdapter(Action)
MUTATIONS = {
    "start_recipe",
    "go_to_step",
    "advance_step",
    "go_back_one_step",
    "pause_recipe",
    "resume_recipe",
}


class Outcome(Strict):
    text: Annotated[str, StringConstraints(min_length=1, max_length=600, strip_whitespace=True)]
    progress: Progress
    ingredient: Label | None = None
    query_tool: Literal["get_ingredient_amount", "lookup_substitute"] | None = None


class Receipt(Strict):
    action: Action
    before: Progress
    after: Progress

    def outcome(self, catalog: dict[str, Recipe]) -> Outcome:
        return apply_action(self.action, self.before, catalog).model_copy(
            update={"progress": self.after},
        )


def normal(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def mentions(text: str, alias: str) -> bool:
    return f" {normal(alias)} " in f" {normal(text)} "


def ingredient_for(recipe: Recipe, reference: str) -> Ingredient | str:
    name = normal(reference)
    exact = [
        item
        for item in recipe.ingredients
        if name in {normal(alias) for alias in [item.name, *item.aliases]}
    ]
    matches = exact or [item for item in recipe.ingredients if mentions(item.name, name)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return "Which ingredient? I have " + " or ".join(item.name for item in matches) + "."
    return f"I couldn't find {reference} in this recipe. Which ingredient did you mean?"


def snapshot(progress: Progress, catalog: dict[str, Recipe]) -> dict:
    recipe = catalog.get(progress.recipe_id or "")
    return {
        **progress.model_dump(),
        "recipe": None
        if recipe is None
        else {
            "name": recipe.name,
            "steps": [step.model_dump() for step in recipe.steps],
        },
    }


def apply_action(action: Action, progress: Progress, catalog: dict[str, Recipe]) -> Outcome:
    def reply(text: str, new_progress: Progress = progress) -> Outcome:
        return Outcome(text=text, progress=new_progress)

    def instruction(recipe: Recipe, number: int, lead: str = "") -> Outcome:
        return reply(
            f"{lead}{recipe.steps[number - 1].text}",
            Progress(recipe_id=recipe.id, step=number, paused=progress.paused),
        )

    recipe = catalog.get(progress.recipe_id or "")
    match action.tool:
        case "greet":
            return reply(
                "Hey! What are we cooking today?"
                if recipe is None
                else f"Hey! We're making {recipe.name.lower()}. Want to keep going?"
            )
        case "thank":
            return reply("You're welcome!")
        case "acknowledge":
            return reply("Take your time. I'm here when you need me.")
        case "clarify":
            return reply("Which recipe, step, or ingredient did you mean?")
        case "outside":
            return reply(
                "I can help with the steps and ingredients for these recipes. "
                "What are you working on?"
            )
        case "list_recipes":
            options = " or ".join(item.name.lower() for item in catalog.values())
            return reply(f"We can make {options}. Which sounds good?")
        case "confirm_switch":
            return reply("Would you like to switch recipes? Say start and the name of the recipe.")
        case "start_recipe":
            assert isinstance(action, Start)
            target = catalog.get(action.recipe_id)
            if target is None:
                return reply("I don't have that recipe. Say which recipe you'd like to start.")
            if target == recipe:
                prefix = (
                    "We're still paused at this step. "
                    if progress.paused
                    else "Right where we left off. "
                )
                return instruction(target, progress.step, prefix)
            lead = (
                f"Let's make {target.name.lower()}. "
                if recipe is None
                else (f"Sure, let's switch to {target.name.lower()}. ")
            )
            return reply(f"{lead}{target.steps[0].text}", Progress(recipe_id=target.id))
    if recipe is None:
        options = " or ".join(item.name.lower() for item in catalog.values())
        return reply(f"We haven't started a recipe yet. Want to make {options}?")
    if isinstance(action, IngredientQuery):
        ingredient = ingredient_for(recipe, action.ingredient)
        if isinstance(ingredient, str):
            return reply(ingredient)
        if action.tool == "get_ingredient_amount":
            text = f"You'll need {ingredient.amount} of {ingredient.name}."
        else:
            text = next(
                (
                    entry.text
                    for entry in recipe.substitutions
                    if entry.ingredient == ingredient.name
                ),
                f"I don't have a swap for {ingredient.name} in this recipe.",
            )
        return Outcome(
            text=text, progress=progress, ingredient=ingredient.name, query_tool=action.tool
        )
    if action.tool == "pause_recipe":
        if progress.paused:
            return reply(f"We're still paused at step {progress.step}.")
        return reply(
            f"Of course. We'll pick up at step {progress.step} when you're ready.",
            progress.model_copy(update={"paused": True}),
        )
    if action.tool == "resume_recipe":
        return reply(
            f"Let's pick up where we left off. {recipe.steps[progress.step - 1].text}",
            progress.model_copy(update={"paused": False}),
        )
    if action.tool == "get_current_step":
        lead = "We paused at" if progress.paused else "We're on"
        return instruction(recipe, progress.step, f"{lead} step {progress.step}. ")
    if action.tool == "repeat":
        return instruction(recipe, progress.step, "Of course. ")
    if progress.paused:
        return reply("We're paused here. Say ‘keep going’ when you're ready to move on.")
    number = progress.step
    lead = ""
    if isinstance(action, Jump):
        number = action.step_number
        lead = f"Sure, step {number}. "
    elif action.tool == "advance_step":
        if number == len(recipe.steps):
            return reply("You're already on the last step. Want me to go over it again?")
        number += 1
    elif action.tool == "go_back_one_step":
        if number == 1:
            return reply("You're already on the first step.")
        number -= 1
        lead = "Sure, let's go back. "
    if not 1 <= number <= len(recipe.steps):
        return reply(
            f"{recipe.name} has steps one through {len(recipe.steps)}. Which step do you want?"
        )
    return instruction(recipe, number, lead)
