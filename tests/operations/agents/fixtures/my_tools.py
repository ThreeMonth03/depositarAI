from typing import Literal

from depositarai.extension import Form, Table, Tool, ToolError

METRES = {"metre": 1, "foot": 0.3048, "mile": 1609.344}


class Convert(Tool):
    purpose = "Convert a length into metres, feet and miles."

    class Input(Form):
        length: float
        unit: Literal["metre", "foot", "mile"]

    def run(self, request):
        if request.length < 0:
            raise ToolError("a length can't be negative")
        metres = request.length * METRES[request.unit]
        rows = [[unit, round(metres / m, 3)] for unit, m in METRES.items()]
        return Table(columns=["unit", "length"], rows=rows)
