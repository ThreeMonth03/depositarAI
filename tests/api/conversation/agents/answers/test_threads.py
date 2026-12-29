"""Check that tool code runs apart from the search and can time out."""

from depositarai.api.conversation.agents.foreign_code import MAX_THREADS
from tests.api.conversation.fixtures.agents import DONE, Site, Threads, use


def test_all_code_of_a_tool_runs_in_its_own_thread():
    Threads.seen.clear()
    site = Site({"uses": [{"tool": "threads", "input": {"word": "a"}}]}, DONE)
    assert site.ask().answer
    assert Threads.seen == ["input apart", "run apart", "result apart"]


def test_a_tool_that_hangs_stops_no_search():
    site = Site(steps=1)
    batch = {"uses": [{"tool": "hanging", "input": {}}]}
    try:
        for _ in range(MAX_THREADS):
            site.replies.extend((batch, DONE))
            assert site.ask().message == "Here you are."
            step = site.last_steps()[0]
            assert step["failure"] == "timeout"
            assert "may still be running" in step["error"]
        site.replies.extend((batch, DONE))
        assert site.ask().message == "Here you are."
        step = site.last_steps()[0]
        assert step["failure"] == "busy"
        assert "did not start" in step["error"]
        site.replies.extend((use("hello"), DONE))
        assert site.ask().answer.displays[0].text == "hello"
        site.agent = "search"
        assert site.ask().search
    finally:
        site.extensions.tools["hanging"].code.release.set()
