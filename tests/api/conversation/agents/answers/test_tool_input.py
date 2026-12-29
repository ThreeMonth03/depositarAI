"""Check which input errors the agent can correct in another use."""

from tests.api.conversation.fixtures.agents import DONE, Site, echo, use


def test_a_wrong_input_goes_back_to_the_model():
    site = Site(use(3), DONE)
    site.ask()
    assert site.last_steps()[0]["error"].startswith("wrong input: word:")
    bad = echo("word")
    bad["input"].update(dict.fromkeys("abcdef", 0))
    site = Site({"uses": [bad]}, DONE)
    site.ask()
    assert len(site.last_steps()[0]["error"].splitlines()) == 5


def test_two_bad_fields_can_be_corrected_in_one_use():
    def correct(question):
        [step] = question["steps"]
        values = step["input"].copy()
        for name, value in {"length": 3, "unit": "foot"}.items():
            if f"{name}:" in step["error"]:
                values[name] = value
        return {"uses": [{"tool": "convert", "input": values}]}

    def finish(question):
        step = question["steps"][-1]
        if "error" in step:
            return {"answer": "I could not convert that."}
        metres = step["result"]["rows"][0][1]
        return {"answer": f"3 feet are {metres} metres."}

    bad = {"tool": "convert", "input": {"length": "three", "unit": "feet"}}
    site = Site({"uses": [bad]}, correct, finish, steps=2, tools=["convert"])
    reply = site.ask("3 feet in metres?")
    assert reply.message == "3 feet are 0.914 metres.", site.last_steps()
    assert len(reply.answer.displays) == 1
