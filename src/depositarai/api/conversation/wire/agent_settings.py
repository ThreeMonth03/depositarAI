"""Read the file in which the operator names agents and tools.

The website needs only the names in it. So this module never loads the code of
the operator.
"""

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator

from depositarai.api.shared.schemas import StrictModel

# The site's own search. No agent can have this name.
SEARCH = "search"
# The site's own tool. The settings can only use it.
CATALOG_SEARCH = "catalog_search"
MAX_TOOL_SECONDS = 30

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")]
_ClassPath = Annotated[str, Field(pattern=r"^\w+(\.\w+)+$")]


class SettingsError(ValueError):
    """Names each wrong key of the file, and what it should be."""

    def __init__(self, *mistakes: str):
        super().__init__("; ".join(mistakes))
        self.mistakes = mistakes


class AgentTitle(StrictModel):
    zh: str = Field(min_length=1, max_length=60)
    en: str = Field(min_length=1, max_length=60)


class ToolSettings(StrictModel):
    path: _ClassPath = Field(alias="class")
    seconds: float | None = Field(default=None, gt=0, le=MAX_TOOL_SECONDS)


class AgentSettings(StrictModel):
    title: AgentTitle
    when: str = Field(min_length=1, max_length=500)
    prompt: str = Field(min_length=1, max_length=8000)
    tools: list[Name] = Field(max_length=8)
    steps: int = Field(default=4, ge=1, le=8)
    path: _ClassPath | None = Field(default=None, alias="class")
    model: Any = None

    @field_validator("model")
    @classmethod
    def no_other_model(cls, _value):
        raise ValueError("an agent can't have a model of its own yet")


class ExtensionSettings(StrictModel):
    # Who finds the agent for a message.
    chooser: Literal["model", "visitor"] = "model"
    agents: dict[Name, AgentSettings] = Field(default_factory=dict)
    tools: dict[Name, ToolSettings] = Field(default_factory=dict)

    @field_validator("agents")
    @classmethod
    def search_is_ours(cls, agents):
        if SEARCH in agents:
            raise ValueError(f"the name {SEARCH} means the site's own search")
        return agents

    @field_validator("tools")
    @classmethod
    def catalog_search_is_ours(cls, tools):
        if CATALOG_SEARCH in tools:
            raise ValueError(f"the site already has a tool {CATALOG_SEARCH}")
        return tools

    def offer(self) -> dict[str, list[dict[str, Any]]]:
        """Return the agents that the page lists, if the visitor chooses."""
        if self.chooser == "model" or not self.agents:
            return {}
        return {
            "agents": [
                {"name": name, "title": agent.title.model_dump()}
                for name, agent in self.agents.items()
            ]
        }


_INDENTATION = "expected more keys below this one. Check the indentation"
# The other words of Pydantic are clear without its code.
_FAULTS = {
    "extra_forbidden": "there is no such key",
    "model_type": _INDENTATION,
    "dict_type": _INDENTATION,
    "string_pattern_mismatch": (
        "expected lower-case letters, digits and _, or my_module.MyClass "
        "for a class"
    ),
}


def faults(error: ValidationError) -> list[str]:
    """Say in one line each which fields are wrong, without their values."""
    found = []
    for each in error.errors(include_input=False, include_url=False):
        place = ".".join(str(part) for part in each["loc"] if part != "[key]")
        words = each["msg"].removeprefix("Value error, ")
        line = f"{place}: {_FAULTS.get(each['type'], words)}"
        found.append(line.removeprefix(": "))
    return found


def checked_settings(value: Any) -> ExtensionSettings:
    """:raises SettingsError: naming each wrong key."""
    try:
        return ExtensionSettings.model_validate(value)
    except ValidationError as error:
        raise SettingsError(*faults(error)) from None


def read_settings(path: str | None) -> ExtensionSettings:
    """Read the JSON file. A site without one has no agents.

    :raises SettingsError: naming what is wrong.
    """
    if not path:
        return ExtensionSettings()
    try:
        value = json.loads(Path(path).read_bytes())
    except (OSError, ValueError) as error:
        reason = type(error).__name__
        raise SettingsError(f"can't read {path} as JSON: {reason}") from None
    return checked_settings(value)
