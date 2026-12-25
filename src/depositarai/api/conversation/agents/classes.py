"""Import classes from the operator's folder and collect mistakes."""

import inspect
from contextlib import contextmanager
from typing import TypeVar

from django.utils.module_loading import import_string

from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.shared.setup_errors import SetupError

_Code = TypeVar("_Code")


@contextmanager
def collect_mistakes(place: str, mistakes: list[str]):
    """Go on after a mistake, so that one run finds all of them."""
    try:
        yield
    except (SettingsError, SetupError) as error:
        mistakes.append(f"{place}: {error}")
    except ModuleNotFoundError as error:
        mistakes.append(f"{place}: the site has no module {error.name}")
    except Exception as error:  # noqa: BLE001
        # The code of an operator can raise anything.
        mistakes.append(f"{place}: {type(error).__name__}: {error}")


def create(path: str, base: type[_Code]) -> _Code:
    """Create an object of a class in the code of the operator."""
    found = import_string(path)
    if isinstance(found, type) and issubclass(found, base):
        if inspect.isabstract(found):
            methods = vars(found)["__abstractmethods__"]
            raise SettingsError(
                f"{path} needs a concrete method " + ", ".join(sorted(methods))
            )
        try:
            return found()
        except Exception as error:
            if not inspect.isabstract(base):
                raise
            raise SettingsError(
                f"{path} constructor failed ({type(error).__name__}). "
                "Construct it without arguments"
            ) from None
    raise SettingsError(f"{path} is no subclass of {base.__name__}")
