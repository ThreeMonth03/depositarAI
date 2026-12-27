"""Limit elapsed time in three ways and require a minimum once."""

from time import monotonic


def test_slow(self):
    started = monotonic()
    self.assertLess(monotonic() - started, 0.1)
    assert monotonic() - started < 0.1
    self.assertGreaterEqual(monotonic() - started, 0.1)
    deadline = monotonic() + 10
    assert monotonic() < deadline
