"""Stand in for the answer model of a single task."""

import contextlib
from unittest.mock import patch

from depositarai.api.shared import answer_model


@contextlib.contextmanager
def answering(output, **counts):
    """Reply with a text, and yield the mock of ``AnswerModelClient.generate``.

    Without a text, the reply is cut off. The task must ask exactly once.
    """
    with (
        patch.object(answer_model, "ModelTransport") as transport,
        patch.object(answer_model, "AnswerModelClient") as planner,
    ):
        generate = planner.return_value.generate
        generate.return_value = {
            "status": "incomplete" if output is None else "ok",
            "visible_output": output or "",
            **counts,
        }
        yield generate
        generate.assert_called_once()
        transport.assert_called_once_with("answer", keep_alive=-1)
        planner.assert_called_once_with(transport.return_value)
