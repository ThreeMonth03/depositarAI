"""Stand in for the file of an operator. The tests copy it."""

from depositarai.extension import Agent, Form, Item, List, Table, Tool


class Measure(Tool):
    purpose = "Count the letters."

    class Input(Form):
        word: str

    def run(self, request):
        if request.word == "link":
            return List(items=[Item(text="a", url="www.example.org")])
        return Table(columns=["letters"], rows=[[len(request.word)]])


class Today(Tool):
    purpose = "Return the date."

    def run(self, request):
        return "2026-10-28"


class Counter(Agent):
    def answer(self, turn):
        if "4" not in turn.reply:
            raise ValueError("no number")
        return turn.reply
