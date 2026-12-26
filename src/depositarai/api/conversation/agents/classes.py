"""Import classes from the operator's folder and collect mistakes."""

import inspect
import sys
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, TypeVar

from django.utils.module_loading import import_string

from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.shared.setup_errors import SetupError

_Code = TypeVar("_Code")
_diagnostics = ContextVar("constructor_diagnostics", default=False)


@contextmanager
def operator_diagnostics():
    """Only the operator's command gets messages from foreign constructors."""
    token = _diagnostics.set(True)
    try:
        yield
    finally:
        _diagnostics.reset(token)


@contextmanager
def collect_mistakes(place: str, mistakes: list[str]):
    """Go on after a mistake, so that one run finds all of them."""
    try:
        yield
    except (SettingsError, SetupError) as error:
        mistakes.append(f"{place}: {error}")
    except Exception as error:  # noqa: BLE001
        # The code of an operator can raise anything.
        mistakes.append(f"{place}: {type(error).__name__}: {error}")


def check_call(
    path: str,
    function: Callable[..., Any],
    name: str,
    *arguments: str,
    asynchronous: bool = False,
) -> None:
    """Check the actual positional call, including binding to the instance."""
    module, _, cls = path.rpartition(".")
    source = getattr(sys.modules.get(module), "__file__", None)
    file = Path(source).name if source else f"{module}.py"
    method = f".{name}" if name else ""
    call = f"{file}: {cls}{method}({', '.join(arguments)})"
    if not callable(function):
        raise SettingsError(f"{call}: define a method")
    if inspect.iscoroutinefunction(function) != asynchronous:
        if asynchronous:
            raise SettingsError(f"{call}: use async def {name}")
        raise SettingsError(f"{call}: use def, without async")
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        raise SettingsError(f"{call}: cannot inspect the signature") from None
    try:
        signature.bind(*arguments)
    except TypeError as error:
        # Only the binding error belongs here. Never print defaults or
        # exceptions raised by the operator's code in a site log.
        raise SettingsError(f"{call}: {error}") from None


def _missing_import(path: str, name: str | None, piece: bool) -> str:
    # Only the operator's command can show values from flow.yaml.
    if piece and not _diagnostics.get():
        return "cannot import a Piece (ModuleNotFoundError). Use module.Class"
    if not name or not all(part.isidentifier() for part in name.split(".")):
        return "cannot import the class. A module is missing"
    module = path.rpartition(".")[0]
    if name == module or module.startswith(name + "."):
        return f"missing module {name}"
    return f"imports a missing dependency {name}"


def create(path: str, base: type[_Code]) -> _Code:
    """Create an object of a class in the code of the operator."""
    piece = inspect.isabstract(base)
    label = "the class" if piece else path
    try:
        found = import_string(path)
    except ModuleNotFoundError as error:
        raise SettingsError(_missing_import(path, error.name, piece)) from None
    except SettingsError:
        if not piece:
            raise
        raise SettingsError(
            "cannot import a Piece. Use module.Class"
        ) from None
    if isinstance(found, type) and issubclass(found, base):
        if inspect.isabstract(found):
            methods = vars(found)["__abstractmethods__"]
            raise SettingsError(
                f"{label} needs a concrete method "
                + ", ".join(sorted(methods))
            )
        check_call(path, found, "")
        try:
            return found()
        # The class of an operator can raise anything.
        except Exception as error:  # noqa: BLE001
            kind = type(error).__name__
            if _diagnostics.get():
                raise SettingsError(f"{path}: {kind}: {error}") from None
            raise SettingsError(
                f"{label} constructor failed ({kind})"
            ) from None
    raise SettingsError(f"{label} is no subclass of {base.__name__}")
