"""Fail one parameter of a test and one fixture."""

import pytest


@pytest.mark.parametrize("value", ["ok", "a b[$x]'"])
def test_call(value):
    assert value == "ok"


@pytest.fixture
def broken():
    raise ValueError


def test_setup(broken):
    pass
