"""Let an agent search the catalog, as a visitor does."""

import time

from pydantic import Field

from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.extension import Form, Item, List, Tool, ToolError

MAX_FOUND = 5


class CatalogSearch(Tool):
    purpose = (
        "Search the catalog of public datasets for a subject. It returns "
        "titles and descriptions of datasets, not what is in their files."
    )
    seconds = 25

    class Input(Form):
        query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)

    async def search(self, request, turn):
        """Search within the deadline and the queues of the turn.

        A slow ranking ends a second before the tool does. The search then
        keeps the order of the index.
        """
        found = await turn.retrieval.search(
            RetrievalRequest(query=request.query, top_k=MAX_FOUND),
            turn.request_id,
            request_deadline=min(
                turn.deadline, time.monotonic() + self.seconds - 1
            ),
        )
        if found["status"] != "ok":
            raise ToolError("the search doesn't work at the moment")
        cards = found["cards"][: found["relevant_count"]]
        return shown(
            (card["title"], card["snippet"], card["url"]) for card in cards
        )


def shown(datasets) -> List:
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
