"""The tools of an operator, as test_agents.py gives them to a site."""

from my_words import PURPOSE

from depositarai.extension import Tool


class Place(Tool):
    purpose = PURPOSE

    def run(self, _request):
        return {name: [s.address, s.key] for name, s in self.services.items()}


class Shout(Place):
    pass
