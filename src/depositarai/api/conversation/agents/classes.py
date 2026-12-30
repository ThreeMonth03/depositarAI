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


def operator_diagnostics_enabled() -> bool:
    return _diagnostics.get()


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
    call = name or "constructor"
    if operator_diagnostics_enabled():
        module, _, cls = path.rpartition(".")
        method = f".{name}" if name else ""
        call = f"{_file(module)}: {cls}{method}({', '.join(arguments)})"
    if not callable(function):
        raise SettingsError(f"{call}: define a method")
    if inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(
        function
    ):
        raise SettingsError(f"{call}: use return instead of yield")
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
        detail = "check the arguments with agents check"
        if operator_diagnostics_enabled():
            detail = str(error)
        raise SettingsError(f"{call}: {detail}") from None


def _file(module: str) -> str:
    source = getattr(sys.modules.get(module), "__file__", None)
    return Path(source).name if source else f"{module}.py"


def _import_failure(path: str, error: Exception) -> str:
    """Say what is missing, or what the module raised."""
    module, _, cls = path.rpartition(".")
    if isinstance(error, ModuleNotFoundError):
        name = error.name or ""
        if not all(part.isidentifier() for part in name.split(".")):
            return "cannot import the class. A module is missing"
        if name == module or module.startswith(name + "."):
            return f"missing module {name}"
        return f"imports a missing dependency {name}"
    # Python keeps a module only if all of it could run.
    if isinstance(error, ImportError) and module in sys.modules:
        return f"{_file(module)} has no class {cls}"
    return f"{type(error).__name__}: {error}"


def create(path: str, base: type[_Code]) -> _Code:
    """Create an object of a class in the code of the operator."""
    # Only the operator's command can show values from flow.yaml.
    hidden = inspect.isabstract(base) and not operator_diagnostics_enabled()
    label = "the class" if hidden else path
    try:
        found = import_string(path)
    # The module of an operator can raise anything.
    except Exception as error:  # noqa: BLE001
        if hidden:
            kind = type(error).__name__
            raise SettingsError(
                f"cannot import the class ({kind}). agents check says why"
            ) from None
        raise SettingsError(_import_failure(path, error)) from None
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
            if operator_diagnostics_enabled():
                raise SettingsError(f"{path}: {kind}: {error}") from None
            raise SettingsError(
                f"{label} constructor failed ({kind})"
            ) from None
    raise SettingsError(f"{label} is no subclass of {base.__name__}")
