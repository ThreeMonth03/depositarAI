"""Read the file in which the operator names agents and tools.

The website needs only the names in it. So this module never loads the code of
the operator.
"""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    Discriminator,
    Field,
    Tag,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from depositarai.api.shared.schemas import StrictModel
from depositarai.transport.http import is_address

# The site's own search. No agent can have this name.
SEARCH = "search"
# The site's own tool. The settings can only use it.
CATALOG_SEARCH = "catalog_search"
MAX_TOOL_SECONDS = 30
# The provider of a service that the operator of the site runs.
OWN = "own"
# One line without control characters, and without a space at either end.
ONE_LINE = re.compile(
    r"[^\x00-\x20\x7f-\x9f]"
    r"(?:[^\x00-\x1f\x7f-\x9f]{0,118}[^\x00-\x20\x7f-\x9f])?"
)
# The names that the chart accepts.
SECRET = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
# For these, the chart opens the network to nothing else.
NEAR = re.compile(
    r"https?://(10(\.[0-9]{1,3}){3}|172\.(1[6-9]|2[0-9]|3[01])(\.[0-9]{1,3}){2}"
    r"|192\.168(\.[0-9]{1,3}){2}"
    r"|[a-z0-9-]+\.[a-z0-9-]+\.svc(\.cluster\.local)?)(:[0-9]+)?(/.*)?"
)
_NEAR_WORDS = (
    "works only with the private IPv4 address or <service>.<namespace>.svc "
    "of a service that you run yourself"
)

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")]
_ClassPath = Annotated[str, Field(pattern=r"^\w+(\.\w+)+$")]


class SettingsError(ValueError):
    """Names each wrong key of the file, and what it should be."""

    def __init__(self, *mistakes: str):
        super().__init__("; ".join(mistakes))
        self.mistakes = mistakes


def _form(fits: Callable[[str], object], expected: str) -> AfterValidator:
    def check(value: str) -> str:
        if not fits(value):
            raise ValueError(f"expected {expected}")
        return value

    return AfterValidator(check)


class ServiceSettings(StrictModel):
    """An address that gets data from a tool."""

    address: Annotated[
        str,
        _form(
            is_address,
            "an address like https://models.example.org/v1, without a key",
        ),
    ]
    # Who runs it. The page Data and privacy names it, except for "own".
    provider: Annotated[
        str, _form(ONE_LINE.fullmatch, "1 to 120 characters on one line")
    ]
    # The Secret of Kubernetes that has the key, as its entry "key".
    key_secret: (
        Annotated[str, _form(SECRET.fullmatch, "the name of a Secret")] | None
    ) = Field(default=None, alias="keySecret")

    @model_validator(mode="after")
    def near(self) -> Self:
        if not NEAR.fullmatch(self.address):
            if self.address.startswith("http://"):
                raise ValueError(f"http:// {_NEAR_WORDS}. Use https://")
            if self.provider == OWN:
                raise ValueError(f"provider: own {_NEAR_WORDS}")
        return self


class AgentTitle(StrictModel):
    zh: str = Field(min_length=1, max_length=60)
    en: str = Field(min_length=1, max_length=60)


class _AnyTool(StrictModel):
    seconds: float | None = Field(default=None, gt=0, le=MAX_TOOL_SECONDS)


class ClassTool(_AnyTool):
    """A tool that the operator has written in Python."""

    path: _ClassPath = Field(alias="class")
    # Each service that gets data from this tool.
    services: list[Name] = Field(default_factory=list, max_length=8)


class InputField(StrictModel):
    """One thing that the model tells the tool of an MCP server."""

    type: Literal["string", "integer", "number", "boolean"]
    description: str = Field(default="", max_length=500)
    # The only texts that the server accepts.
    enum: list[str] = Field(default_factory=list, max_length=300)
    # The server gets a list of such values.
    many: bool = Field(default=False, alias="list")
    # The model can leave it out.
    optional: bool = False
    nullable: bool = False

    @model_validator(mode="after")
    def enum_of_texts(self) -> Self:
        if self.enum and self.type != "string":
            raise ValueError("only a field of the type string has an enum")
        return self


class McpTool(_AnyTool):
    """A tool of an MCP server.

    The model reads only what stands here. So a server can't change what our
    model is told, and the site starts without asking it.
    """

    # The service with the address of the server.
    mcp: Name
    # It goes into a header of HTTP, too.
    tool: Annotated[
        str,
        _form(
            re.compile("[!-~]{1,128}").fullmatch,
            "the name that the server gives it, without spaces",
        ),
    ]
    purpose: str = Field(min_length=1, max_length=1000)
    input: dict[Annotated[str, Field(min_length=1)], InputField] = Field(
        default_factory=dict, max_length=50
    )

    @property
    def services(self) -> list[str]:
        return [self.mcp]


def _kind(value: object):
    """Say which of the two an operator means, before anything is checked."""
    return "[mcp]" if type(value) is dict and "mcp" in value else "[class]"


_Tool = Annotated[
    Annotated[ClassTool, Tag("[class]")] | Annotated[McpTool, Tag("[mcp]")],
    Discriminator(_kind),
]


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
    def no_other_model(cls, _value: object):
        raise ValueError("an agent can't have a model of its own yet")


class ExtensionSettings(StrictModel):
    # Who finds the agent for a message.
    chooser: Literal["model", "visitor"] = "model"
    agents: dict[Name, AgentSettings] = Field(default_factory=dict)
    services: dict[Name, ServiceSettings] = Field(default_factory=dict)
    tools: dict[Name, _Tool] = Field(default_factory=dict)

    @field_validator("agents")
    @classmethod
    def search_is_ours(cls, agents: dict[Name, AgentSettings]):
        if SEARCH in agents:
            raise ValueError(f"the name {SEARCH} means the site's own search")
        return agents

    @field_validator("tools")
    @classmethod
    def catalog_search_is_ours(cls, tools: dict[Name, _Tool]):
        if CATALOG_SEARCH in tools:
            raise ValueError(f"the site already has a tool {CATALOG_SEARCH}")
        return tools

    @field_validator("tools")
    @classmethod
    def services_exist(cls, tools: dict[Name, _Tool], info: ValidationInfo):
        # It isn't there if a service itself is wrong.
        known = info.data.get("services")
        missing = [
            f"{name}: services has no {service}"
            for name, tool in tools.items()
            for service in tool.services
            if known is not None and service not in known
        ]
        if missing:
            raise ValueError("; ".join(missing))
        return tools

    @model_validator(mode="after")
    def services_used(self) -> Self:
        """Open the network only for what the page can name."""
        used = {name for tool in self.tools.values() for name in tool.services}
        unused = [
            f"services.{name}: no tool uses it"
            for name in self.services
            if name not in used
        ]
        if unused:
            raise ValueError("; ".join(unused))
        return self

    def data_users(self, model: str | None) -> dict[str, list[dict[str, Any]]]:
        """Return who gets data outside, for the page Data and privacy.

        :param model: who runs the answer model, unless it is the operator.
        """
        if not self.agents:
            return {}
        rows = []
        for agent in self.agents.values():
            names = {
                self.services[service].provider
                for name, tool in self.tools.items()
                if name in agent.tools
                for service in tool.services
            }
            names |= {model} if model else set()
            providers = sorted(names - {OWN})
            title = agent.title.model_dump()
            rows.append({"title": title, "providers": providers})
        return {"agents": rows}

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


# Words of Pydantic and of this module that no file has.
_NO_KEYS = {"[key]", "[class]", "[mcp]"}


def faults(error: ValidationError) -> list[str]:
    """Say in one line each which fields are wrong, without their values."""
    return [line for _, line in field_faults(error)]


def field_faults(error: ValidationError):
    """Pair each fault with its top-level field, or None for the whole form."""
    for each in error.errors(include_input=False, include_url=False):
        keys = [str(part) for part in each["loc"] if part not in _NO_KEYS]
        place = ".".join(keys)
        words = each["msg"].removeprefix("Value error, ")
        line = f"{place}: {_FAULTS.get(each['type'], words)}"
        yield keys[0] if keys else None, line.removeprefix(": ")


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
