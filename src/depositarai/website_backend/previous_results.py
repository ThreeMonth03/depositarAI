"""Store what the next turn needs to know about the displayed results.

The record is separate from the session. A website of another release that
can't read it goes on without the results.
"""

from pydantic import Field

from depositarai.api.conversation.wire_types import DatasetId
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.query import MAX_QUERY_CHARS


class PreviousResults(StrictModel):
    version: int
    successful: bool
    dataset_ids: tuple[DatasetId, ...] = Field(max_length=20)
    focused_dataset_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    record_question: str | None = Field(
        default=None,
        max_length=MAX_QUERY_CHARS,
        exclude_if=lambda value: value is None,
    )
    message: str | None = Field(
        default=None,
        max_length=MAX_QUERY_CHARS,
        exclude_if=lambda value: value is None,
    )


def restore_previous_results(session, raw):
    if raw == str(session.version).encode():
        session.has_previous_results = True
    elif raw and raw.startswith(b"{"):
        try:
            previous = PreviousResults.model_validate_json(raw)
        except ValueError:
            return
        if previous.version == session.version:
            session.has_previous_results = previous.successful
            session.previous_dataset_ids = previous.dataset_ids
            session.focused_dataset_id = previous.focused_dataset_id
            session.record_question = previous.record_question
            session.message = previous.message


def encode_previous_results(session):
    if session.previous_dataset_ids:
        return (
            PreviousResults(
                version=session.version,
                successful=session.has_previous_results,
                dataset_ids=session.previous_dataset_ids,
                focused_dataset_id=session.focused_dataset_id,
                record_question=session.record_question,
                message=session.message,
            )
            .model_dump_json()
            .encode()
        )
    return (
        str(session.version).encode() if session.has_previous_results else b""
    )
