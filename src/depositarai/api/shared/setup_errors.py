"""Write one log line when a part of the setup fails, and why."""

import logging
import re
from contextlib import contextmanager
from pathlib import Path

from depositarai.catalog.errors import BundleError
from depositarai.eligibility import EligibilityError

LOGGER = logging.getLogger(__name__)
_reasons = {}


class SetupError(ValueError):
    """Names a wrong setting, never a text of a request or of a service."""


@contextmanager
def noted(part: str):
    """Log a reason once, and again only after it has changed.

    Another number in the same sentence is no change.
    """
    reason = kind = None
    try:
        yield
    except Exception as error:
        reason = str(error)
        if not isinstance(error, (SetupError, BundleError, EligibilityError)):
            # This message can hold a text of a request or of a service.
            name = getattr(error, "filename", None)
            file = Path(name).name if isinstance(name, str) else ""
            reason = f"{type(error).__name__} {file}".strip()
        kind = re.sub(r"[0-9]+", "", reason)
        if _reasons.get(part) != kind:
            LOGGER.warning("%s: %s", part, reason)
        raise
    finally:
        _reasons[part] = kind
