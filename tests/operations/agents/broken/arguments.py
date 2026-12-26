"""Classes that ask for more arguments than the site passes."""

from depositarai.extension import Agent, Tool


class Measure(Tool):
    purpose = "Count."

    def run(self, request, locale):
        pass


class Today(Tool):
    def __init__(self, clock):
        pass


class Counter(Agent):
    def answer(self, turn, *, region):
        pass
