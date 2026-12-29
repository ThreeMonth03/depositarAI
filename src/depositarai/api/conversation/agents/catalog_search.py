"""Let an agent search the catalog, as a visitor does."""

from collections.abc import Iterable

from pydantic import Field

from depositarai.api.conversation.context import TurnContext
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.backend_contract import BackendFailure
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.extension import Form, Item, List, Tool, ToolError

MAX_FOUND = 5
SEARCH_MODELS = ("embedding", "reranker")


class CatalogSearch(Tool):
    purpose = (
        "Search the catalog of public datasets for a subject. It returns "
        "titles and descriptions of datasets, not what is in their files."
    )
    seconds = 25

    class Input(Form):
        query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)

    async def search(
        self, request: Input, turn: TurnContext, *, deadline: float
    ):
        """Search within the deadline and the queues of the turn.

        Leave the tool a second to return the index order if ranking times out.
        """
        found = await turn.retrieval.search(
            RetrievalRequest(query=request.query, top_k=MAX_FOUND),
            turn.request_id,
            request_deadline=min(turn.deadline, deadline),
        )
        if found["status"] != "ok":
            raise BackendFailure("the search doesn't work at the moment")
        cards = found["cards"][: found["relevant_count"]]
        return shown(
            (card["title"], card["snippet"], card["url"]) for card in cards
        )


def shown(datasets: Iterable[tuple[str, str, str]]) -> List:
    """Return the title, the description and the link of each dataset.

    :raises ToolError: without any dataset.
    """
    items = [
        Item(text=title[:300], note=note[:400], url=url)
        for title, note, url in datasets
    ]
    if not items:
        raise ToolError("the catalog has nothing on this subject")
    return List(items=items)
