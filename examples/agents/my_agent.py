import re

from depositarai.extension import Agent

NUMBER = r"\d+(?:\.\d+)?"


class Careful(Agent):
    def answer(self, turn):
        results = [step.result for step in turn.steps]
        found = f"{turn.message} {turn.previous} {turn.now} {results}"
        for number in re.findall(NUMBER, turn.reply):
            if number not in re.findall(NUMBER, found):
                raise ValueError(f"no tool returned {number}")
        note = "（由程式換算）" if turn.language == "zh" else " (computed)"
        return turn.reply + note
