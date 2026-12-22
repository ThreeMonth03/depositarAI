"""Produce a pass and two skips for the CI proof adapters."""

import unittest

import pytest

pytestmark = pytest.mark.unit


class Probe(unittest.TestCase):
    def test_pass(self):
        pass

    @unittest.skip("fixture")
    def test_explained_skip(self):
        self.fail()

    @unittest.skip("")
    def test_unexplained_skip(self):
        self.fail()


@pytest.mark.xfail(run=False, reason="fixture does not execute")
def test_expected_failure_without_execution():
    pytest.fail()
