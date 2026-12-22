"""Limit the elapsed time twice and require a minimum once."""

from time import monotonic


def test_slow(self):
    started = monotonic()
    self.assertLess(monotonic() - started, 0.1)
    assert monotonic() - started < 0.1
    self.assertGreaterEqual(monotonic() - started, 0.1)
