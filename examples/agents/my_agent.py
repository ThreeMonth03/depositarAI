from depositarai.extension import Agent, Turn


class Careful(Agent):
    def answer(self, turn: Turn) -> str:
        if turn.language == "zh":
            units = {"metre": "公尺", "foot": "英尺", "mile": "英里"}
            sentence = "{}約為 {}。（由程式換算）"
            between, gap = " 或 ", ""
            failed, empty = "這次換算失敗。", "沒有換算結果。"
        else:
            units = {"metre": "m", "foot": "ft", "mile": "mi"}
            sentence = "{} is about {}. (computed)"
            between, gap = " or ", " "
            failed, empty = "Conversion failed.", "No conversion."

        sentences = []
        for step in turn.steps:
            if step.error or "rows" not in step.result:
                sentences.append(failed)
                continue
            unit = step.input["unit"]
            source = f"{step.input['length']} {units[unit]}"
            values = [
                f"{length} {units[name]}"
                for name, length in step.result["rows"]
                if name != unit
            ]
            sentences.append(sentence.format(source, between.join(values)))
        return gap.join(sentences) or empty
