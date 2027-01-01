"""Check and try your own agents and tools. Only ask and choose need a model.

    check FILE                     read the settings and load the classes
    tool FILE NAME INPUT           use one tool; INPUT is JSON
    ask FILE MESSAGE --agent NAME --replies REPLIES
                                   play a whole answer; you are the model
    ask FILE MESSAGE               ask the models of the site
    choose FILE MESSAGES           count how often the model finds the agent
    mcp NAME ADDRESS PROVIDER      write the settings for an MCP server

FILE is the settings file in YAML. Your Python files lie beside it. If this
machine reaches a service only elsewhere, add --at NAME=ADDRESS.
"""

import argparse
import asyncio
import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import chdir, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import TypeAdapter, ValidationError

from depositarai.api.conversation.agents.answer import (
    NoAnswerError,
    choose_agent,
)
from depositarai.api.conversation.agents.classes import operator_diagnostics
from depositarai.api.conversation.agents.load import (
    MAX_RESULTS_CHARS,
    Extensions,
    load,
)
from depositarai.api.conversation.agents.use_tool import outcome, use_tool
from depositarai.api.conversation.agents.yaml_settings import Loader, read_yaml
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import PlacedPiece
from depositarai.api.conversation.wire.agent_settings import (
    OWN,
    SEARCH,
    ExtensionSettings,
    Name,
    ServiceSettings,
    SettingsError,
    checked_settings,
    faults,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import QueryContext
from depositarai.api.shared import setup_errors
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.api.shared.mcp import McpError
from depositarai.api.shared.model_service import read_key
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.extension import Agent, List, Table, Text
from depositarai.operations.shared.agent_files import add_settings, read_files
from depositarai.operations.shared.check_models import (
    NO_CATALOG,
    Models,
    engine_without_catalog,
)
from depositarai.site import SITE
from depositarai.transport.http import is_address

from .mcp import as_settings, ask_for_tools
from .trial import Trial, print_json, with_invented_datasets

_SERVICES = TypeAdapter(dict[Name, ServiceSettings])
_SITE = Settings("development", NO_CATALOG, Path("/"), Path("/"))
# Packages of this command that the image of the search API doesn't have.
NOT_ON_THE_SITE = (
    *("asgi_lifespan", "certifi", "httpcore", "httpx", "hypothesis"),
    *("iniconfig", "packaging", "pluggy", "py", "pygments", "pytest"),
    *("sniffio", "sortedcontainers"),
)
_NO_MODEL = (
    "There is no usable reply from the models. SEARCH_API_ANSWER_API, "
    "_ADDRESS and _MODEL name the one that answers, and the same with SCOPE "
    "the one that checks each message. Without such a model, set "
    "SEARCH_API_SCOPE_USE=answer."
)


class _Replies(Loader):
    """Read a date as the text that a model would send."""


_Replies.add_constructor(
    "tag:yaml.org,2002:timestamp", _Replies.construct_scalar
)


def _check_name(name: str, known: Iterable[str]):
    if name not in known:
        names = ", ".join(known) or "none"
        raise SettingsError(f"{name} is none of these: {names}")


def _read_replies(path: Path):
    """:raises SettingsError: if a comma has cut an answer into two."""
    replies = read_yaml(path, list, _Replies)
    for number, reply in enumerate(replies, 1):
        if type(reply) is dict and "answer" in reply and len(reply) > 1:
            raise SettingsError(
                f"{path}: reply {number}: an answer has nothing beside it. "
                "Put a text with a comma in quotes"
            )
    return replies


def _request(message: str, agent: str | None = None):
    # The page sends the clock and the zone of the visitor.
    now = datetime.now(UTC).isoformat(timespec="seconds")
    context = QueryContext(reference_time=now, timezone=SITE.timezone)
    try:
        return TurnRequest(query=message, agent=agent, context=context)
    except ValidationError:
        raise SettingsError(
            f"a message has 1 to {MAX_QUERY_CHARS} visible characters: "
            f"{message[:40]}"
        ) from None


def _turn(message: str, models: Models | None = None):
    now = time.monotonic()
    return TurnContext(
        _SITE,
        models,
        RetrievalEngine(models, _SITE),
        _request(message),
        "try",
        arrived=now,
        started=now,
    )


def _input_import(step: PlacedPiece):
    kind = step.piece.Input
    if isinstance(kind, type):
        return f"from {kind.__module__} import {kind.__name__}"
    # The only union that the loader accepts is Request.
    return "from depositarai.api.conversation.context import Request"


def _show_arrows(
    listing: str, steps: Mapping[str, PlacedPiece], own: frozenset[str]
):
    """Show each site step and its immediate neighbours in flow order."""
    incoming = {
        name: [f"entry.{port}" for port in step.entries]
        for name, step in steps.items()
    }
    visible = set(own)
    for name, step in steps.items():
        for port, target in step.targets.items():
            if target == "end":
                continue
            incoming[target].append(f"{name}.{port}")
            if name in own or target in own:
                visible.update((name, target))

    names = [name for name in steps if name in visible]
    heading = f"{listing} (flow.yaml)"
    print(f"{heading}: {', '.join(names or steps)}")
    for name in names:
        step = steps[name]
        cls = type(step.piece)
        sources = ", ".join(incoming[name]) or "summary"
        print(
            f"   {name}: {cls.__module__}.{cls.__name__}"
            f" <- {sources} | {_input_import(step)}"
        )
        outcomes = [
            f"{port}: {kind.__name__} -> {step.targets.get(port, 'unused')}"
            for port, kind in step.piece.Output.items()
        ]
        print(f"      {', '.join(outcomes)}")


def _show_steps(extensions: Extensions):
    for name, steps in (
        ("message", extensions.steps),
        ("literal", extensions.literal),
        ("summary", extensions.summary),
    ):
        override = extensions.flow_overrides.get(name)
        if override:
            _show_arrows(name, steps, override.own)
            for key, fields in override.changed.items():
                print(
                    f"{name}.{key} differs from built-in ({', '.join(fields)})"
                )
            continue
        if extensions.flow_overrides:
            print(f"{name} (built-in)")
            continue
        print(f"{name} (built-in): {', '.join(steps)}")
        for step, placed in steps.items():
            cls = type(placed.piece)
            print(f"   {step}: {cls.__module__}.{cls.__name__}")
    for line in extensions.missing_rows():
        print(line)


def _replaced(code: Agent):
    own, names = type(code), ("after_tools", "answer")
    found = [n for n in names if getattr(own, n) is not getattr(Agent, n)]
    return ", ".join(found) or "nothing"


def check(file: Path, settings: ExtensionSettings, extensions: Extensions):
    print(f"Settings: {file.name}")
    _show_steps(extensions)
    for name, tool in extensions.tools.items():
        fields = ", ".join(tool.form["properties"])
        print(f"tool {name}: {tool.code.purpose}")
        print(f"   The model fills in: {fields or 'nothing, without Input'}")
    for name, agent in extensions.agents.items():
        given = agent.settings
        print(f"agent {name}: {given.title.zh}, {given.title.en}")
        print(f"   It gets a message when: {given.when}")
        print(f"   Its tools: {', '.join(given.tools) or 'none'}")
        twice = [name for name, n in Counter(given.tools).items() if n > 1]
        if twice:
            print(f"   More than once in this list: {', '.join(twice)}")
        if given.tools:
            print(f"   At most {given.steps} uses per message")
        if given.path:
            print(f"   Its class replaces: {_replaced(agent.code)}")
    for name, service in settings.services.items():
        runs = "you" if service.provider == OWN else service.provider
        print(f"service {name}: {service.address}, run by {runs}")
    if extensions.agents:
        print(f"For each message, the {extensions.chooser} chooses the agent.")
    else:
        print("No agents configured.")
    return 0


def try_tool(extensions: Extensions, name: str, text: str):
    _check_name(name, extensions.tools)
    try:
        given = json.loads(text)
    except ValueError as error:
        raise SettingsError(f"the input is not JSON: {error}") from None
    step, display = asyncio.run(
        use_tool(_turn(name), extensions, name, given, MAX_RESULTS_CHARS)
    )
    print_json("The model reads", outcome(step) if step.error else step.result)
    if step.error:
        return 1
    if display is None:
        print("The page doesn't show it.")
    else:
        _print_page(display)
    return 0


def ask(
    extensions: Extensions,
    message: str,
    agent: str | None,
    replies: Path | None,
):
    if agent:
        _check_name(agent, extensions.agents)
        # As if the visitor had chosen it.
        extensions = replace(extensions, chooser="visitor")
    elif extensions.chooser == "visitor":
        raise SettingsError("name an agent with --agent, as the visitor does")
    models = Trial(_read_replies(replies) if replies else None)
    engine = engine_without_catalog(models, extensions)
    reply = asyncio.run(engine.turn(_request(message, agent), "try"))
    if reply.answer:
        print(f"page: {reply.message}")
        for display in reply.answer.displays:
            _print_page(display)
        return 0
    if models.silent and not replies:
        print(_NO_MODEL)
        return 1
    print("No agent answers, so the site goes on without one:")
    if reply.status == "rejected":
        print(f"page: {reply.message}")
    else:
        print("It searches the catalog for the message.")
    return 1


def _print_page(display: Table | List | Text):
    if isinstance(display, Table):
        rows = [display.columns, *display.rows]
    elif isinstance(display, List):
        rows = [
            list(filter(None, (item.text, item.note, item.url)))
            for item in display.items
        ]
    else:
        rows = [[display.text]]
    for row in rows:
        print(f"page:    {' | '.join(row)}")


def choose(extensions: Extensions, path: Path):
    wanted = read_yaml(path, dict)
    # An operator can measure the model before it may choose on the site.
    extensions = replace(extensions, chooser="model")
    counts = {name: Counter() for name in (*extensions.agents, SEARCH)}
    for name, messages in wanted.items():
        _check_name(name, counts)
        if type(messages) is not list:
            raise SettingsError(f"{path}: {name}: expected a list of messages")
        for message in messages:
            turn = _turn(str(message), Models())
            try:
                got = asyncio.run(choose_agent(turn, extensions))
            except (BackendFailure, TimeoutError):
                print(_NO_MODEL)
                return 1
            counts[name]["right" if got == name else "missed"] += 1
            if got != name:
                counts[got]["wrong"] += 1
                print(f"{got} gets this, but {name} should: {message}")
    for name, count in counts.items():
        print(
            f"{name}: {count['right']} right, {count['missed']} missed, "
            f"{count['wrong']} that belong elsewhere"
        )
    return int(any(count["missed"] for count in counts.values()))


def print_tools(name: str, address: str, provider: str, at: Sequence[str]):
    """Print settings for each tool that an MCP server has."""
    try:
        key = read_key(f"{name}_service_key")
    except setup_errors.SetupError as error:
        raise SettingsError(str(error)) from None
    service = {"address": address, "provider": provider}
    if key:
        service["keySecret"] = f"{name.replace('_', '-')}-key"
    try:
        services = _SERVICES.validate_python({name: service})
    except ValidationError as error:
        raise SettingsError(*faults(error)) from None
    _move(services, at)
    tools = ask_for_tools(services[name].address, key)
    print(as_settings(name, service, tools), end="")
    return 0


def _move(services: Mapping[str, ServiceSettings], at: Sequence[str]):
    """Ask services at other addresses, for example through a tunnel."""
    for each in at:
        name, _, address = each.partition("=")
        _check_name(name, services)
        if not is_address(address):
            raise SettingsError(
                f"--at {name}: expected an address like http://127.0.0.1:8080"
            )
        services[name].address = address


def _path(text: str):
    # The code of the operator runs in another folder.
    return Path(text).absolute()


def _parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, others in (
        ("check", ()),
        ("tool", ("name", "input")),
        ("ask", ("message",)),
        ("choose", ("messages",)),
        ("mcp", ("name", "address", "provider")),
    ):
        command = commands.add_parser(name)
        command.set_defaults(at=[])
        if name != "mcp":
            command.add_argument("file", type=_path)
        for other in others:
            kind = _path if other == "messages" else str
            command.add_argument(other, type=kind)
        if name in {"tool", "ask", "mcp"}:
            command.add_argument(
                "--at",
                action="append",
                metavar="NAME=ADDRESS",
                help="where this machine reaches a service",
            )
        if name == "ask":
            command.add_argument("--agent", help="skip the choice")
            command.add_argument(
                "--replies",
                type=_path,
                help="YAML list of replies to use in place of the model's",
            )
    return parser


def _explain(what: str, error: BaseException):
    """Print why something failed. The log of the site has only its kind."""
    print(f"why: {what}: {_reason(error)}")


def _reason(error: BaseException):
    if isinstance(error, ValidationError):
        return f"{error.title}.{faults(error)[0]}"
    if isinstance(error, NoAnswerError):
        why = error.__cause__
        return f"{error}: {_reason(why)}" if why else f"{error}"
    if isinstance(error, TimeoutError):
        return "it took too long"
    if isinstance(error, McpError):
        return str(error)
    return f"{type(error).__name__}: {error}"


def _show_setup_faults():
    """Print what is wrong with the models that the operator has named."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("why: %(message)s"))
    logging.basicConfig(handlers=[handler], level=logging.CRITICAL, force=True)
    setup_errors.LOGGER.setLevel(logging.WARNING)


@contextmanager
def _as_on_the_site():
    """Let the code of the operator find no more than it has on the site.

    That is no other package, and no file of the folder without its path.
    """
    names = [name for name in NOT_ON_THE_SITE if name in sys.modules]
    before = {name: sys.modules[name] for name in names}
    # Python refuses to import such a name.
    hidden: dict[str, Any] = dict.fromkeys(NOT_ON_THE_SITE)
    sys.modules.update(hidden)
    try:
        with TemporaryDirectory() as empty, chdir(empty):
            yield
    finally:
        for name in NOT_ON_THE_SITE:
            del sys.modules[name]
        sys.modules.update(before)


@contextmanager
def _what_install_refuses():
    """Show a file that can't go to the site like a wrong setting."""
    try:
        yield
    except (OSError, ValueError) as error:
        raise SettingsError(str(error)) from None


def _site_settings(file: Path):
    """Read the settings, and check the folder before its code can run."""
    with _what_install_refuses():
        files = read_files(file.parent)
    settings = checked_settings(read_yaml(file, dict))
    with _what_install_refuses():
        add_settings(files, file.read_bytes())
    return settings


def _run(options: argparse.Namespace):
    if options.command == "mcp":
        return print_tools(
            options.name, options.address, options.provider, options.at
        )
    if options.command == "check":
        settings = _site_settings(options.file)
    else:
        settings = checked_settings(read_yaml(options.file, dict))
    _move(settings.services, options.at)
    with operator_diagnostics():
        extensions = with_invented_datasets(
            load(settings, options.file.parent)
        )
    extensions = replace(extensions, explain=_explain)
    if options.command == "check":
        return check(options.file, settings, extensions)
    if options.command == "tool":
        return try_tool(extensions, options.name, options.input)
    if options.command == "ask":
        return ask(extensions, options.message, options.agent, options.replies)
    return choose(extensions, options.messages)


def main(arguments: Sequence[str] | None = None):
    parser = _parser()
    options = parser.parse_args(arguments)
    if options.command == "ask" and options.replies and not options.agent:
        parser.error("--replies needs --agent")
    _show_setup_faults()
    try:
        with _as_on_the_site():
            return _run(options)
    except SettingsError as error:
        for mistake in error.mistakes:
            print(f"wrong: {mistake}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
