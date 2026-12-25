"""Undo what the command changes in its own process."""

import logging

import pytest

from depositarai.api.shared import setup_errors


@pytest.fixture(autouse=True)
def the_log_stays_as_it_was():
    root = logging.getLogger()
    loggers = (root, setup_errors.LOGGER)
    levels, handlers = [logger.level for logger in loggers], [*root.handlers]
    yield
    root.handlers[:] = handlers
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)
