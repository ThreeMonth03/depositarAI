"""Count private API contract changes and check the readiness reply.

Release checks compare the version from /v1/version. For individual turns,
the API uses the presence of X-Depositar-Turn-Contract to choose fields.
"""

# Add an entry for each change of the contract. The first one is version 5.
CHANGES = (
    "conditions-v1 format groups and per-condition card labels.",
    "relevant_count orders results reaching the reranker relevance floor "
    "first.",
    "/v1/overview returns cited, checked sentences about returned datasets.",
    "Turns return the plan they executed and the reranker scores of their "
    "cards; the website keeps both for consented traces only.",
    "Literal file-extension condition groups in states, plans, conditions "
    "and card labels.",
    "Plans carry the Chinese topic that ranks Chinese metadata when the "
    "topic is written in another language.",
    "A turn the waiting line cannot take returns status degraded: a plain "
    "search of the latest text with no conditions, reranking or overview, "
    "keeping the state.",
    "A card's temporal_coverage has source metadata or title; a title's "
    "period stands in when the metadata declares no dates.",
    "A turn may apply one typed edit to committed conditions.",
    "Turns can suggest and atomically select one supported condition pair. "
    "Typed edits reuse the retrieval and ranking text of the last search.",
    "Exact publisher, data type and language filters, facets, and TIFF.",
    "Cards can carry a separately inferred language.",
    "Cards can carry the publisher's language labels.",
    "Degraded text searches commit their literal query and clear conditions. "
    "The website server keeps the literal reply to a choice for fallback.",
    "Search state carries typed versus map area provenance.",
    "Localized file conflict and open coverage omission labels.",
    "Cards can carry a private publisher ID when the website asks for it.",
    "A turn carries no pending question and offers no choices or condition "
    "pairs. Its plan has only the edits that the API applied.",
    "The reply can say which text ranked the datasets, and notices have only "
    "the codes, labels and explanations that a turn sends.",
    "An edit can carry the message that selected the previous results.",
    "The notices about a file version have codes, and a file without a link "
    "can have an empty name.",
    "The reply to a follow-up says what it added, removed and kept. The "
    "notice conditions_cleared is gone, and the notices about a plain search "
    "have no labels. The field applied_place_label is gone.",
    "A refusal can be for a person in distress. A reply can say that the "
    "words of its message must not be stored, and a turn with scope_override "
    "says whether the refused message was judged.",
    "An edit can carry the datasets of the previous results, so that their "
    "cards stay in place.",
    "A notice names the words that a turn only searched for as text. Another "
    "says that a message left the search as it was.",
    "A reply about shown datasets can quote their files.",
    "Licence filters and facets, with a value for all open licences. Cards "
    "carry their licence and number of files.",
    "A turn can name the agent that the visitor chose, and the message before "
    "if an agent answered it. An agent answers with tables, lists and texts.",
    "Cards can say that a location comes from the files or from the text.",
    "A filter for how to get the files. A card can carry notes from the table "
    "of the filters, with a link to the page of the publisher. "
    "A condition edit can restore a search resolved by the website. "
    "A turn can offer earlier topics, newest first. A dataset question "
    "can point to one by number without running a search. "
    "A turn uses log_without_question for the words that logs must omit. "
    "Retrieval replies use api_version 1. The version endpoint reports "
    "free_text_search_answers separately from dataset_overview.",
    "Cards can carry file access, the relation to the requested period, "
    "matching CSV column indices and the processing steps.",
    "Cards can carry citation details. "
    "A short result list can suggest up to two filters to remove. "
    "Cards can show two file descriptions with their names. "
    "CSV previews can carry the layout and original column positions. "
    "A CSV can quote the publisher’s statement about what one row represents.",
    "Cards can flag truncated descriptions and show requested filename years "
    "outside the stated period. "
    "A busy reply can mark a charged subject check. "
    "The website can offer a summary only on request. "
    "Catalog counts answer without committing a plan or a search. "
    "A search can report more relevant results with more_relevant. "
    "A message or condition edit can carry the page locale. "
    "Saved retrieval text can carry search words separately from the topic. "
    "The serving API can explain a dataset in a fresh search.",
    "A summary sentence with one source can name a checked field and "
    "the file that supplied it. "
    "An empty search can show a dataset for each suggested filter removal "
    "and count matches for up to four removals or the topic alone. "
    "A search can carry a line below the summary in result_note. "
    "Search words name the forms used for recall and absent quoted phrases. "
    "A catalog filter can offer alternatives beyond the returned cards. "
    "Cards can describe their relation to a town. "
    "A summary request can carry the applied administrative area.",
    "A count can offer its selection for a catalog search. "
    "A time edit can keep the months and days of its bounds. "
    "The website can ask at /v1/dataset how complete a description is.",
    "A card can explain the first file matching a requested format. "
    "A card without any other text can name two files. "
    "A catalog count can commit a search with count_selection and give "
    "its answer in followup_notice. "
    "A turn can carry the earlier searches with their conditions, and its "
    "message can return to one.",
    "The check of a description can show where else the record states a "
    "missing entry.",
    "A refusal can name the page that answers a question about the site.",
    "This page can be the help on using the page itself.",
)
CONVERSATION_CONTRACT_VERSION = 4 + len(CHANGES)
# Remove after 2027-03-31: a site can go back to these versions, or update
# from them. Two different contracts had the number 35. What we send to it
# suits both.
OLDEST_VERSION = 32
CITATION_VERSION = 35
PLACE_CHOICES_VERSION = 36
TURN_LOCALE_VERSION = 37
OVERVIEW_FIELDS_VERSION = 38
REMOVAL_OFFERS_VERSION = 38
RESULT_NOTE_VERSION = 38
SEARCH_WORDS_VERSION = 38
ALTERNATIVES_VERSION = 38
PLACE_RELATION_VERSION = 38
COUNT_SELECTION_VERSION = 39
FORMAT_MATCH_VERSION = 40
COUNT_PAGE_VERSION = 40
EARLIER_SEARCHES_VERSION = 40
FOUND_FACTS_VERSION = 41
ABOUT_SITE_VERSION = 42
PAGE_HELP_VERSION = 43
SUPPORTED_CONTRACTS = (
    OLDEST_VERSION,
    CITATION_VERSION,
    PLACE_CHOICES_VERSION,
    *range(TURN_LOCALE_VERSION, CONVERSATION_CONTRACT_VERSION + 1),
)


def verify_ready(value: object, documents: int, *, reranker: bool):
    # Without a reranker, the search API doesn't mention it.
    names = {"ready", "documents", *(["reranker_ready"] if reranker else ())}
    if (
        type(value) is not dict
        or value.keys() != names
        or value["ready"] is not True
        or value.get("reranker_ready", True) is not True
        or type(value["documents"]) is not int
        or value["documents"] != documents
    ):
        raise ValueError("readiness")
