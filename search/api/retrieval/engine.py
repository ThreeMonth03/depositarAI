"""Retrieve verified state and filter candidates before bounded ranking."""

import asyncio
import contextvars
import hashlib
import json
import re
import time
import unicodedata
from collections import Counter, OrderedDict
from concurrent.futures import Future
from contextlib import nullcontext
from datetime import date
from itertools import zip_longest
from pathlib import Path
from threading import Thread

from search.catalog.errors import BundleError
from search.catalog.policy import (
    CATALOG_FIELDS,
    MAX_FACET_OPTIONS,
    effective_languages,
)
from search.catalog.query import normalize_query
from search.eligibility import EligibilityError
from search.planning.conditions import (
    is_area_preference,
    is_map_area,
    validate_conditions,
)
from search.planning.predicates import combine
from search.request_policy import (
    runtime_request_policy_sha256,
)
from search.reranker.contract import (
    LOCK_WAIT_S,
    MAX_CANDIDATES,
    MODEL_ID,
    MODEL_REVISION,
    PASSAGE_VERSION,
    RELEVANCE_FLOOR,
    REQUEST_DEADLINE_S,
    passage,
    replay_release_id,
    text_sha256,
    validate_ranking,
    validate_request,
)

from ..shared import catalog
from ..shared.admission import (
    PLAIN_SEARCH_SLOTS,
    PUBLIC_PLAIN_SLOTS,
    Busy,
    Slots,
)
from ..shared.backend import (
    RETRIEVAL_TIMEOUT_S,
    observe_stage,
)
from ..shared.backend_contract import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    before_rerank_deadline,
)
from ..shared.catalog import withdrawals
from ..shared.stages import current_trace, stage_status
from .results import RANKING, ValidatedSearch, add_card_area

# True while a plain search runs: CPU retrieval in its own slots, never the
# reranker. A context variable leaves search() in the form the shared
# request policy reads, and holds only for the task that set it.
_PLAIN = contextvars.ContextVar("plain_search", default=False)

# Han ideographs; Latin words, kana and Hangul mark other languages.
_HAN = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_OTHER = re.compile("[A-Za-z]+|[\u3040-\u30ff\uac00-\ud7af]")
_DATE_IDENTIFIER = re.compile(r"[12][0-9]{3}(?:-[0-9]{2,4}){0,2}")

# Pauses before asking the shared reranker again after it answered busy.
RERANK_BUSY_PAUSES_S = (0.25, 0.5, 1.0)
RERANK_SCORE_CACHE_SIZE = 2048


def _observe_conditions(result, found, retained):
    trace = current_trace.get()
    if trace is not None:
        trace.checked_conditions(
            [row["dataset_id"] for row in found.rows],
            result.get("_condition_states", {}),
            result.get("_condition_parts", {}),
            {row["dataset_id"] for row in retained.rows},
        )


def _observe_ranking(result, found):
    trace = current_trace.get()
    if trace is not None and result["rerank_status"] in {
        "applied",
        "fallback",
    }:
        trace.ranked(found.rows, result.get("_scores", {}))


def _chinese(text):
    """Whether Han characters outnumber Latin words, kana and Hangul."""
    return len(_HAN.findall(text)) > len(_OTHER.findall(text))


def ranking_queries(request, rows):
    """Return the query text that ranks each row.

    The reranker scores a query and metadata in different languages far
    lower for the same need, often below the relevance floor. Rows whose
    title, tags and description are not in the query's language, Chinese
    or not, are therefore ranked with the query's translation when one was
    supplied: the Chinese form of a query not written in Chinese, or the
    first English form of a Chinese query. Other forms never rank.
    """
    query = unicodedata.normalize("NFKC", request.query)
    chinese = _chinese(query)
    other = request.query_en[0] if request.query_en else None
    if not chinese:
        other = request.query_zh
    if other is None:
        return [query] * len(rows)
    other = unicodedata.normalize("NFKC", other)
    return [
        other
        if _chinese(" ".join([row["title"], *row["tags"], row["notes"]]))
        != chinese
        else query
        for row in rows
    ]


def alternate_queries(request):
    """Return the other forms of a query that also retrieve candidates.

    Metadata in one language shares few words with a query in another, and
    its vectors are often not the nearest either, so neither index branch
    finds it. A query not written in Chinese therefore also retrieves with
    its Chinese form, and a Chinese query with its English forms, when they
    were supplied. These forms only add candidates; ranking_queries
    decides which text ranks each.
    """
    forms = request.query_en
    if not _chinese(unicodedata.normalize("NFKC", request.query)):
        forms = [request.query_zh] if request.query_zh is not None else []
    # Case differences retrieve the same keywords: search each text once.
    texts = {normalize_query(request.query).casefold(): None}
    for form in map(normalize_query, forms):
        texts.setdefault(form.casefold(), form)
    return [text for text in texts.values() if text is not None]


def ranking_calls(texts):
    """Split rows into reranker calls: one query text and at most
    ``MAX_CANDIDATES`` passages each.

    :param texts: the query text that ranks each row (see ranking_queries).
    :return: ``(text, row indices)`` for each call, texts in the order of
        their first row and each text's rows in retrieval order.
    """
    calls = []
    for text in dict.fromkeys(texts):
        group = [i for i, value in enumerate(texts) if value == text]
        calls.extend(
            (text, group[start : start + MAX_CANDIDATES])
            for start in range(0, len(group), MAX_CANDIDATES)
        )
    return calls


def merged_ranking(parts, count):
    """Combine the rankings of disjoint row groups into one.

    The reranker scores each passage on its own, so scores from separate
    calls compare directly.

    :param parts: ``(row indices, order, scores)`` for each call.
    :param count: the number of rows, all covered by the parts.
    :return: the order and per-row scores; a single call from a reranker
        that predates scores keeps its order and returns ``None`` scores.
    :raises ValueError: when separate calls lack scores to compare.
    """
    if len(parts) == 1:
        return parts[0][1:]
    if any(scores is None for _, _, scores in parts):
        raise ValueError("rankings without scores cannot be merged")
    scores = [0.0] * count
    for indices, _, values in parts:
        for index, value in zip(indices, values, strict=True):
            scores[index] = value
    return sorted(range(count), key=lambda i: (-scores[i], i)), scores


async def rank_when_free(attempt, deadline):
    """Await ``attempt`` again while the shared reranker answers busy.

    The reranker answers busy after waiting ``LOCK_WAIT_S`` for a ranking
    another client runs, such as the other release during a switch. Another
    attempt is sent only while that wait still fits. Other failures are
    never repeated.

    :param attempt: a coroutine function given the seconds left.
    :param deadline: monotonic deadline for all attempts and pauses.
    :return: the first answer that is not busy.
    :raises BackendBusy: when the reranker is still busy.
    """
    left = deadline - time.monotonic()
    if left <= 0:
        raise BackendTimeout("rerank deadline")
    try:
        async with asyncio.timeout(left):
            for pause in (*RERANK_BUSY_PAUSES_S, None):
                try:
                    with before_rerank_deadline(deadline):
                        return await attempt(left)
                except BackendBusy:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise BackendTimeout("rerank deadline") from None
                    if pause is None or left - pause <= LOCK_WAIT_S:
                        raise
                    await asyncio.sleep(pause)
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise BackendTimeout("rerank deadline") from None
                    if left <= LOCK_WAIT_S:
                        raise
    except TimeoutError:
        raise BackendTimeout("rerank deadline") from None


def _keep_map_candidates(rows, parts, limit):
    """Make room for both map result groups within the returned-card limit."""
    selected = rows[:limit]
    if limit < 2 or len(selected) < limit:
        return selected
    first = parts[selected[0]["dataset_id"]]["place"]
    other = next(
        (row for row in rows if parts[row["dataset_id"]]["place"] != first),
        None,
    )
    if other is not None and other not in selected:
        return (*selected[:-1], other)
    return selected


def public_conditions(plan):
    value = plan["time"]
    interval = validate_conditions({"time": value})["time"] if value else None
    place = plan.get("place")
    return {
        "time": {
            "start": date.fromordinal(interval[0]).isoformat()
            if value["start"]
            else None,
            "end": date.fromordinal(interval[1]).isoformat()
            if value["end"]
            else None,
            "field": "data_coverage",
            "relation": "overlaps",
            "endpoints": "inclusive",
        }
        if interval
        else None,
        "place": None if is_area_preference(place) else place,
        "formats": plan["formats"],
        "extensions": plan["extensions"],
        **{name: plan[name] for name in CATALOG_FIELDS if name in plan},
    }


MAX_FACET_BYTES = 48 * 1024
FACET_PRELOAD_SECONDS = 5


def _facet_order(option):
    value = option["value"]
    return -option["count"], value.casefold(), value


def _facet_options(metadata, name, condition):
    selected = set(condition.get("include", ())) | set(
        condition.get("exclude", ())
    )

    def values(row):
        return (
            effective_languages(row)
            if name == "language"
            else row.get(name, ())
        )

    counts = Counter(value for row in metadata for value in set(values(row)))
    return [
        {"value": value, "count": counts[value]}
        for value in counts.keys() | selected
    ]


def _facet_size(value):
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    )


def bounded_facets(options, conditions, budget=MAX_FACET_BYTES):
    """Reserve applied choices and bound the remaining options collectively."""
    conditions = conditions or {}
    facets, available = {}, {}
    for name, choices in options.items():
        condition = conditions.get(name) or {}
        selected = set(condition.get("include", ())) | set(
            condition.get("exclude", ())
        )
        facets[name] = [item for item in choices if item["value"] in selected]
        available[name] = sorted(
            (item for item in choices if item["value"] not in selected),
            key=_facet_order,
        )[: MAX_FACET_OPTIONS - len(facets[name])]
    remaining = budget - _facet_size(facets)
    # Reserve applied choices first, then consider the highest count in each
    # field before moving to lower-ranked options.
    for options in zip_longest(*available.values()):
        for name, option in zip(available, options, strict=True):
            if option is None:
                continue
            size = _facet_size(option) + 1
            if size <= remaining:
                facets[name].append(option)
                remaining -= size
    for options in facets.values():
        options.sort(key=_facet_order)
    return facets


def result_facets(metadata, conditions):
    """Count each exact label once per displayed dataset."""
    return bounded_facets(
        {
            name: _facet_options(metadata, name, conditions.get(name) or {})
            for name in CATALOG_FIELDS
        },
        conditions,
    )


def executable_conditions(parsed):
    conditions = {}
    if parsed["time"] is not None:
        conditions["time"] = {
            key: parsed["time"][key] for key in ("start", "end")
        }
    for name in ("place", "formats", "extensions", *CATALOG_FIELDS):
        if parsed.get(name) is not None:
            conditions[name] = parsed[name]
    if is_area_preference(conditions.get("place")):
        del conditions["place"]
    validate_conditions(conditions)
    return conditions


_STATES = {"match", "outside", "unknown"}


def _checked_condition_states(response, ids, conditions, manifest_sha256):
    """Accept only complete, self-consistent labels for the asked IDs."""
    if (
        type(response) is not dict
        or set(response) != {"states", "parts", "manifest_sha256"}
        or response["manifest_sha256"] != manifest_sha256
    ):
        raise ValueError("condition metadata identity mismatch")
    states, parts = response["states"], response["parts"]
    if (
        type(states) is not dict
        or type(parts) is not dict
        or set(states) != set(ids)
        or set(parts) != set(ids)
    ):
        raise ValueError("incomplete or invalid condition labels")
    for key in ids:
        state, part = states[key], parts[key]
        if (
            type(state) is not str
            or state not in _STATES
            or type(part) is not dict
            or set(part) != set(conditions)
            or any(
                type(s) is not str or s not in _STATES for s in part.values()
            )
            or combine(part.values()) != state
        ):
            raise ValueError("incomplete or invalid condition labels")
    return states, parts


def without_withdrawn(found, withdrawn):
    if not withdrawn:
        return found
    return ValidatedSearch(
        tuple(row for row in found.rows if row["dataset_id"] not in withdrawn),
        found.query_sha256,
    )


def without_excluded_versions(found, excludes):
    if excludes is None:
        return found
    return ValidatedSearch(
        tuple(row for row in found.rows if not excludes(row["title"])),
        found.query_sha256,
    )


def eligibility_unavailable(result):
    result.update(status="unavailable", warnings=["eligibility_unavailable"])
    result.pop("rerank_relevance_cutoff", None)


def _replay_evidence(result, settings):
    replay = result.pop("_rerank_capture")
    # CatalogBundle.load verified this directory name against the manifest
    # before its documents supplied any retrieval rows.
    if (
        replay is None
        or result["status"] != "ok"
        or result["rerank_status"] != "applied"
        or not result["cards"]
    ):
        return
    match = re.fullmatch(r"sha256-([0-9a-f]{64})", settings.bundle_path.name)
    if match is None or not re.fullmatch(r"[0-9a-f]{40}", settings.revision):
        return
    versions = replay.pop("versions")
    if len(versions) != 1 or None in versions:
        return
    ((model_sha256, prompt_sha256),) = versions
    bundle_id = match[1]
    result["rerank_replay"] = {
        **replay,
        "bundle_id": bundle_id,
        "catalog_manifest_sha256": result["catalog_manifest_sha256"],
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
        "model_sha256": model_sha256,
        "prompt_sha256": prompt_sha256,
        "release_id": replay_release_id(bundle_id, settings.revision),
        "release_revision": settings.revision,
        "passage_version": PASSAGE_VERSION,
    }


def _record_rank_group(replay, rows, group, payload, sent):
    text = payload["query"]
    query = {"text": text, "sha256": text_sha256(text)}
    queries = replay["queries"]
    if query not in queries:
        queries.append(query)
    index = queries.index(query)
    inputs = replay["inputs"]
    if sent:
        replay["calls"].append([len(inputs) + i for i in sent])
    replay["cache_hits"].extend(
        len(inputs) + i for i in range(len(group)) if i not in sent
    )
    inputs.extend(
        {
            "dataset_id": rows[i]["dataset_id"],
            "query_index": index,
            "passage_sha256": text_sha256(document),
        }
        for i, document in zip(group, payload["passages"], strict=True)
    )


def _literal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _bounded_identifier(query, value):
    return bool(
        re.search(
            rf"(?<![a-z0-9_.-]){re.escape(value)}(?![a-z0-9_-]|\.[a-z0-9])",
            query,
        )
    )


def _exact_title(query, title):
    if query == title:
        return True
    if len(_HAN.findall(title)) < 4 and len(title.split()) < 2:
        return bool(title) and any(
            left + title + right in query
            for left, right in ('""', "“”", "《》", "「」", "『』", "«»")
        )
    start = r"(?<![a-z0-9])" if title[0].isascii() else ""
    end = r"(?![a-z0-9])" if title[-1].isascii() else ""
    return bool(re.search(start + re.escape(title) + end, query))


def _exact_slug(query, slug):
    if query == slug:
        return True
    return (
        not _DATE_IDENTIFIER.fullmatch(slug)
        and bool(re.search(r"[0-9_-]", slug))
        and len(slug) >= 5
        and _bounded_identifier(query, slug)
    ) or _bounded_identifier(query, "/dataset/" + slug)


def _exact_identifier(row, query, exact_ids):
    if exact_ids is not None:
        return row["dataset_id"] in exact_ids
    return _bounded_identifier(query, row["dataset_id"]) or _exact_slug(
        query, _literal(row["name"])
    )


def _exact_candidate(rows, query, exact_ids):
    matches = []
    for row in rows:
        if _exact_identifier(row, query, exact_ids) or _exact_title(
            query, _literal(row["title"])
        ):
            matches.append(row["dataset_id"])
    return matches[0] if len(matches) == 1 else None


def _verified_conditions(result, identifier):
    states = result.get("_condition_states")
    return states is None or states.get(identifier) == "match"


def _verified_subject(request, result, first, rows, literal_query):
    """Qualify a unique literal subject with independently matched evidence."""
    identifier = first["dataset_id"]
    parts = result.get("_condition_parts", {}).get(identifier, {})
    if not _verified_conditions(result, identifier):
        return False
    if not (
        parts.get("time") == "match"
        or any(
            parts.get(field) == "match"
            and (group := getattr(request.conditions, field))
            and group.include
            for field in ("formats", "extensions")
        )
    ):
        return False
    subject = _literal(request.query)
    # The planned subject must be present in the user's wording. A translated
    # or narrowed topic alone cannot establish this kind of exact match.
    if literal_query and not _exact_title(literal_query, subject):
        return False
    matches = [
        row["dataset_id"]
        for row in rows
        if _exact_title(_literal(row["title"]), subject)
    ]
    return matches == [identifier]


def _guard_ranked_first(request, result, rows, literal_query, exact_ids):
    if result["rerank_status"] != "applied" or not rows:
        return
    query = _literal(request.query)
    literal = _literal(literal_query) if literal_query else None
    pinned = _exact_candidate(rows, literal or query, exact_ids)
    if pinned and not _verified_conditions(result, pinned):
        pinned = None
    relevant = result.get("_relevant")
    if relevant is not None and not relevant and not pinned:
        first = _ordered_rows(rows, result)[0]
        if _verified_subject(request, result, first, rows, literal):
            pinned = first["dataset_id"]
    if pinned:
        result["_pinned_first"] = pinned
        if relevant is not None:
            relevant.add(pinned)


def _ordered_rows(rows, result):
    states = result.get("_condition_states", {})
    relevant = result.get("_relevant")
    parts = result.get("_condition_parts", {})
    pinned = result.get("_pinned_first")

    # Preserve ranked order within each relevance and condition group.
    return sorted(
        rows,
        key=lambda row: (
            pinned is not None and row["dataset_id"] != pinned,
            relevant is not None and row["dataset_id"] not in relevant,
            parts.get(row["dataset_id"], {}).get("place") == "unknown",
            states.get(row["dataset_id"]) == "unknown",
        ),
    )


class RetrievalEngine:
    def __init__(self, backend, settings):
        self.backend, self.settings = backend, settings
        self.retrieval_slots = Slots(
            max(2, getattr(settings, "turn_slots", 1))
        )
        # Injected adapters may still need a local group limit. Production
        # claims the shared runner at the actual HTTP exchange.
        self.rerank_slots = (
            None if getattr(backend, "model_slots", None) else Slots(1)
        )
        self.score_cache = OrderedDict()
        self.score_revocations = OrderedDict()
        self.score_revoked_until = 0
        self.reranker_scores = None
        self._facet_metadata = None
        self._facet_preload: asyncio.Task | None = None
        # Separate, so plain searches never take an admitted turn's room.
        self.plain_slots = Slots(PLAIN_SEARCH_SLOTS)

    async def preload_facets(self):
        """Wait briefly for the optional facet labels during readiness."""
        try:
            await asyncio.wait_for(
                asyncio.shield(self.start_facet_preload()),
                FACET_PRELOAD_SECONDS,
            )
        except TimeoutError:
            pass

    def start_facet_preload(self):
        if self._facet_preload is None:
            self._facet_preload = asyncio.create_task(self._load_facets())
        return self._facet_preload

    async def _load_facets(self):
        read = Future()
        # A blocked filesystem read can outlive the app. Keep it out of the
        # default executor so event-loop shutdown can also finish.
        try:
            Thread(target=self._read_facets, args=(read,), daemon=True).start()
            self._facet_metadata = await asyncio.wrap_future(read)
        except Exception:  # noqa: BLE001
            # Optional labels stay absent for the rest of this process.
            pass

    def _read_facets(self, read):
        if not read.set_running_or_notify_cancel():
            return
        try:
            read.set_result(catalog.read_facet_metadata(self.settings))
        except Exception as error:  # noqa: BLE001
            # Relay every read failure to the awaiting request.
            read.set_exception(error)

    @property
    def supports_place(self):
        metadata = self._facet_metadata
        return bool(metadata and "extent" in next(iter(metadata.values())))

    async def outside_preferred_area(self, key, identifiers):
        from .index import code_area_members, place_state

        metadata = self._facet_metadata
        if metadata is None:
            try:
                bundle = await asyncio.to_thread(
                    catalog.sealed_bundle, self.settings
                )
            except (BundleError, OSError):
                return set()
            metadata = bundle.condition_metadata
        candidates = {
            key: metadata[key] for key in identifiers if key in metadata
        }
        members = code_area_members(candidates, key)
        return {
            identifier
            for identifier, row in candidates.items()
            if place_state(identifier, row, members, key) == "outside"
        }

    def candidate_limit(self, request):
        """Return how many candidates a search keeps and reports."""
        return (
            max(request.top_k, self.settings.rerank_candidates)
            if self.settings.rerank_enabled
            else request.top_k
        )

    def retrieval_limit(self, request):
        """Return how many candidates a search retrieves.

        Fusion orders the hits of both index branches by combined rank, so
        a hit that only one branch ranks well falls past the first
        candidate_limit, which hold roughly the best half of each branch. A
        reranked search therefore retrieves twice as many and keeps the
        best ranked (see kept_candidates); a search without the reranker
        keeps the fused order and needs no more.
        """
        limit = self.candidate_limit(request)
        if not self.settings.rerank_enabled or _PLAIN.get():
            return limit
        return 2 * limit

    async def retrieve_candidates(
        self, request, result, call, excluded, *, exact_ids=()
    ):
        """Retrieve candidates that exclude withdrawn datasets at recall.

        Both index branches exclude the current withdrawal list, so
        withdrawn datasets never take candidate slots that eligible ones
        would fill. Both also search with the query's other forms (see
        alternate_queries).

        :raises EligibilityError: when the withdrawal list cannot be read.
        """
        conditions = executable_conditions(result["parsed_conditions"])
        maximum = self.retrieval_limit(request)
        payload = {
            "query": normalize_query(request.query),
            "top_k": maximum,
            "conditions": conditions,
            "withdrawn": sorted(withdrawals(self.settings).ids | excluded),
        }
        alternates = alternate_queries(request)
        if alternates:
            # Omitted otherwise: a search without them sends what it did.
            payload["alternates"] = alternates
        if exact_ids:
            payload["exact_ids"] = list(exact_ids)
        envelope = await call("retrieve", payload, RETRIEVAL_TIMEOUT_S)
        found = ValidatedSearch.from_report(
            request.query,
            envelope,
            conditions=conditions,
            manifest_sha256=self.settings.manifest_sha256,
            maximum=maximum,
        )
        if found.vector_fallback:
            result["warnings"].append("vector_recall_unavailable")
        return found

    async def verify_conditions(self, result, found, call):
        """Label every retrieved candidate with its condition states.

        kept_candidates counts the labels of the candidates kept.
        """
        conditions = executable_conditions(result["parsed_conditions"])
        if not conditions:
            return found
        with observe_stage("conditions"):
            ids = [row["dataset_id"] for row in found.rows]
            states, parts = {}, {}
            if ids:
                response = await call(
                    "condition_states",
                    {"ids": ids, "conditions": conditions},
                    10,
                )
                states, parts = _checked_condition_states(
                    response, ids, conditions, self.settings.manifest_sha256
                )
            result["_condition_states"] = states
            result["_condition_parts"] = parts
            if "outside" in states.values():
                _observe_conditions(
                    result, found, ValidatedSearch((), found.query_sha256)
                )
                raise ValueError(
                    "index prefilter disagrees with sealed metadata"
                )
            result["applied_conditions"] = result["parsed_conditions"]
            result["filter_scope"] = "index_prefilter"
        return found

    async def _verify_eligible(self, result, found, call):
        found = await self.verify_conditions(result, found, call)
        with observe_stage("eligibility"):
            filtered = without_withdrawn(found, withdrawals(self.settings).ids)
        _observe_conditions(result, found, filtered)
        return filtered, len(filtered.rows) != len(found.rows)

    def _confirm_eligible(self, found, changed, rerank_status):
        if changed and rerank_status == "fallback":
            raise EligibilityError(
                "ranking unavailable after withdrawal change"
            )
        if not withdrawals(self.settings).ids.isdisjoint(
            row["dataset_id"] for row in found.rows
        ):
            raise EligibilityError("withdrawals changed during ranking")

    def _score_session_active(self, session):
        return (
            session is not None
            and session.seconds_left() > 0
            and session.key not in self.score_revocations
            and asyncio.get_running_loop().time() >= self.score_revoked_until
        )

    def forget_scores(self, session):
        """Purge cached scores and fence any ranking already in flight."""
        for key in list(self.score_cache):
            if key[0] == session.key:
                self.score_cache.pop(key)[1].cancel()
        seconds = session.seconds_left()
        if seconds <= 0 or session.key in self.score_revocations:
            return
        loop = asyncio.get_running_loop()
        self.score_revocations[session.key] = loop.call_later(
            seconds, self.score_revocations.pop, session.key, None
        )
        if len(self.score_revocations) > RERANK_SCORE_CACHE_SIZE:
            # Preserve revoked keys' protection even under reset churn.
            _, timer = self.score_revocations.popitem(last=False)
            self.score_revoked_until = max(
                self.score_revoked_until, timer.when()
            )
            timer.cancel()

    def _remember_scores(self, session, learned):
        if not learned or not self._score_session_active(session):
            return
        loop = asyncio.get_running_loop()
        for key, score in learned.items():
            previous = self.score_cache.pop(key, None)
            if previous is not None:
                previous[1].cancel()
            timer = loop.call_later(
                session.seconds_left(), self.score_cache.pop, key, None
            )
            self.score_cache[key] = score, timer
        while len(self.score_cache) > RERANK_SCORE_CACHE_SIZE:
            _, (_, timer) = self.score_cache.popitem(last=False)
            timer.cancel()

    def _score_cache_identity(self, session):
        if not self._score_session_active(session):
            return None
        policy = runtime_request_policy_sha256(
            Path(__file__).resolve().parents[3]
        )
        if policy is None:
            return None
        return (
            session.key,
            policy,
            self.settings.manifest_sha256,
            MODEL_ID,
            MODEL_REVISION,
        )

    async def _rank_group(self, payload, rank, learned, identity, reuse):
        if identity is None:
            order, scores, version = await rank(payload)
            return order, scores, range(len(payload["passages"])), {version}
        # The model scores one passage at a time. The complete input to a
        # score is the exact rank query and projected passage, regardless
        # of the current batch, retrieval order or filter.
        text, passages = validate_request(payload)
        prefix = text.encode() + b"\0"
        keys = [
            (*identity, hashlib.sha256(prefix + value.encode()).digest())
            for value in passages
        ]
        scores, missing, versions = self._cached_scores(keys, reuse)
        if missing:
            order, fresh, version = await rank(
                {"query": text, "passages": [passages[i] for i in missing]}
            )
            versions.add(version)
            if fresh is None:
                if len(missing) == len(keys):
                    return order, None, missing, versions
                raise ValueError("reranker omitted scores for a partial group")
            for i, score in zip(missing, fresh, strict=True):
                learned[keys[i]] = score, version
                scores[i] = score
        return (
            sorted(range(len(scores)), key=lambda i: (-scores[i], i)),
            scores,
            missing,
            versions,
        )

    def _cached_scores(self, keys, reuse):
        scores = [None] * len(keys)
        versions = set()
        if reuse and self.reranker_scores is True:
            for i, key in enumerate(keys):
                hit = self.score_cache.get(key)
                if hit is not None:
                    scores[i], version = hit[0]
                    versions.add(version)
                    self.score_cache.move_to_end(key)
        return (
            scores,
            [i for i, score in enumerate(scores) if score is None],
            versions,
        )

    async def _rank_groups(
        self, request, rows, rank, remaining, identity, reuse, inputs
    ):
        parts, learned = [], {}
        for text, group in ranking_calls(ranking_queries(request, rows)):
            remaining()
            payload = {
                "query": text,
                "passages": [passage(rows[i]) for i in group],
            }
            order, scores, sent, versions = await self._rank_group(
                payload, rank, learned, identity, reuse
            )
            if inputs is not None:
                _record_rank_group(inputs, rows, group, payload, sent)
                inputs["versions"].update(versions)
            parts.append((group, order, scores))
        remaining()
        return parts, learned

    async def rerank_candidates(
        self, request, result, found, call, deadline, session
    ):
        """Rerank verified candidates, retaining their order on failure.

        Rows ranked with different query texts (see ranking_queries) are
        merged by score. The relevance band uses the best score across all
        groups before truncation. An older reranker leaves relevance
        unknown. All calls share one request deadline, within which a
        reranker busy with another client is asked again (see
        rank_when_free).
        """
        if not self.settings.rerank_enabled or not found.rows or _PLAIN.get():
            return found
        stage_status("rerank", "unmeasured")
        result["rerank_status"] = "fallback"
        try:
            async with (
                self.rerank_slots.claim()
                if self.rerank_slots
                else nullcontext()
            ):
                identity = self._score_cache_identity(session)
                clock = time.monotonic()
                ranking_deadline = min(clock + REQUEST_DEADLINE_S, deadline)

                def remaining():
                    left = ranking_deadline - time.monotonic()
                    if left <= 0:
                        raise BackendTimeout("rerank deadline")
                    return left

                async def rank(payload):
                    value = await rank_when_free(
                        lambda left: call("rerank", payload, left),
                        ranking_deadline,
                    )
                    remaining()
                    digests = (
                        value.pop("_reranker_digests", None)
                        if value is not None
                        else None
                    )
                    order, scores = validate_ranking(
                        value, len(payload["passages"])
                    )
                    self.reranker_scores = scores is not None
                    return order, scores, tuple(digests) if digests else None

                reuse = self.reranker_scores is True
                parts, learned = await self._rank_groups(
                    request,
                    found.rows,
                    rank,
                    remaining,
                    identity,
                    reuse,
                    result["_rerank_capture"],
                )
                result["timing_ms"]["rerank"] = round(
                    (time.monotonic() - clock) * 1000, 3
                )
                order, scores = merged_ranking(parts, len(found.rows))
                self._remember_scores(session, learned)
            if scores is not None:
                # Host tools also import retrieval helpers without Pydantic.
                from .schemas import relevance_cutoff

                cutoff = relevance_cutoff(max(scores), RELEVANCE_FLOOR)
                result["_scores"] = {
                    found.rows[i]["dataset_id"]: score
                    for i, score in enumerate(scores)
                }
                result["_relevant"] = {
                    found.rows[i]["dataset_id"]
                    for i, score in enumerate(scores)
                    if score >= cutoff
                }
                result["rerank_relevance_cutoff"] = cutoff
            found = ValidatedSearch(
                tuple(found.rows[i] for i in order), found.query_sha256
            )
            result.update(ranking="nvidia-rerank", rerank_status="applied")
            stage_status("rerank", "executed")
        except BackendTimeout:
            result["warnings"].append("rerank_timeout")
        except (Busy, BackendBusy):
            result["warnings"].append("rerank_busy")
        except (BackendFailure, ValueError, TypeError):
            stage_status("rerank", "failed")
            result["warnings"].append("rerank_unavailable")
        return found

    def kept_candidates(self, request, result, found):
        """Keep the best ranked candidate_limit candidates and count their
        condition states.

        Without a ranking these are the first in fused order, as when no
        more were retrieved (see retrieval_limit).
        """
        rows = found.rows
        place = request.conditions.place
        if place or result.get("_pinned_first"):
            rows = _ordered_rows(rows, result)
        if is_map_area(place):
            rows = _keep_map_candidates(
                rows, result["_condition_parts"], request.top_k
            )
        found = ValidatedSearch(
            tuple(rows[: self.candidate_limit(request)]), found.query_sha256
        )
        result["candidate_count"] = len(found.rows)
        states = result.get("_condition_states")
        counts = result["condition_counts"]
        for row in found.rows:
            status = "not_checked"
            if states is not None:
                status = states[row["dataset_id"]]
            counts[status] += 1
        if counts["unknown"]:
            # First, as when conditions were counted before ranking.
            result["warnings"].insert(0, "unknown_condition_results_retained")
        return found

    async def plain_search(self, request, request_id):
        """Search with only the CPU index and embedding services.

        It runs within its own slots, so it never takes an admitted turn's
        room, and never calls the reranker.

        :raises Busy: when no plain slot is free; nothing ran.
        """
        token = _PLAIN.set(True)
        try:
            slots = PUBLIC_PLAIN_SLOTS.get()
            async with slots.claim() if slots is not None else nullcontext():
                return await self.search(request, request_id)
        finally:
            _PLAIN.reset(token)

    async def search(
        self,
        request,
        request_id,
        session=None,
        *,
        capture_replay=False,
        request_deadline=float("inf"),
        literal_query=None,
        exclude_version=None,
        omit_dataset=None,
        exact_ids=None,
    ):
        """Retrieve, check and rank candidates for verified conditions.

        :raises Busy: when no retrieval slot is free; nothing ran.
        """
        start = time.monotonic()
        deadline = min(start + 120, request_deadline)
        result = {
            "api_version": "1-draft",
            "request_id": request_id,
            "revision": self.settings.revision,
            "catalog_manifest_sha256": self.settings.manifest_sha256,
            "mode": "ai",
            "status": "ok",
            "decision": "search",
            "cards": [],
            "ranking": RANKING,
            "rerank_status": "not_run"
            if self.settings.rerank_enabled
            else "disabled",
            "candidate_count": 0,
            "warnings": [],
            "timing_ms": {},
            "context_used": None,
            "parsed_conditions": request.conditions.model_dump(),
            "applied_conditions": None,
            "filter_scope": "none",
            "condition_counts": {
                "match": 0,
                "unknown": 0,
                "outside": 0,
                "not_checked": 0,
            },
            "relevant_count": None,
            "rerank_scores": None,
            "_rerank_capture": {
                "queries": [],
                "inputs": [],
                "calls": [],
                "cache_hits": [],
                "versions": set(),
            }
            if capture_replay
            else None,
        }

        async def call(stage, payload, timeout):
            clock = time.monotonic()
            try:
                remaining = deadline - clock
                if remaining <= 0:
                    raise BackendTimeout("request deadline exhausted")
                return await self.backend.call(
                    stage, payload, min(timeout, remaining)
                )
            finally:
                result["timing_ms"][stage] = round(
                    (time.monotonic() - clock) * 1000, 3
                )

        def finish():
            result.pop("_condition_states", None)
            result.pop("_condition_parts", None)
            result.pop("_relevant", None)
            result.pop("_scores", None)
            _replay_evidence(result, self.settings)
            result["timing_ms"]["total"] = round(
                (time.monotonic() - start) * 1000, 3
            )
            return result

        slots = self.plain_slots if _PLAIN.get() else self.retrieval_slots
        try:
            async with slots.claim():
                with observe_stage("retrieval"):
                    excluded = {omit_dataset} if omit_dataset else set()
                    found = await self.retrieve_candidates(
                        request, result, call, excluded, exact_ids=exact_ids
                    )
                    checked = withdrawals(self.settings)
                    found = without_withdrawn(found, checked.ids | excluded)
                    found = without_excluded_versions(found, exclude_version)
        except Busy:
            raise
        except (BackendFailure, ValueError, TypeError, KeyError) as error:
            # An unreadable withdrawal list never serves withdrawn datasets.
            warning = (
                "eligibility_unavailable"
                if isinstance(error, EligibilityError)
                else "retrieval_unavailable"
            )
            result.update(status="unavailable", warnings=[warning])
            return finish()
        try:
            found, changed = await self._verify_eligible(result, found, call)
        except EligibilityError:
            eligibility_unavailable(result)
            return finish()
        except (BackendFailure, ValueError, TypeError, KeyError):
            result.update(status="unavailable")
            result["warnings"].append("condition_filter_unavailable")
            return finish()
        if changed:
            # Score the filtered group afresh after losing a candidate.
            session = None
        found = await self.rerank_candidates(
            request, result, found, call, deadline, session
        )
        _observe_ranking(result, found)
        try:
            with observe_stage("eligibility"):
                self._confirm_eligible(found, changed, result["rerank_status"])
        except EligibilityError:
            eligibility_unavailable(result)
            return finish()
        _guard_ranked_first(
            request, result, found.rows, literal_query, exact_ids
        )
        found = self.kept_candidates(request, result, found)
        self.render_cards(
            request, result, found, keep_pin=literal_query is not None
        )
        self.add_facets(result)
        return finish()

    def render_cards(self, request, result, found, *, keep_pin=False):
        rows = _ordered_rows(found.rows, result)[: request.top_k]
        if not keep_pin:
            result.pop("_pinned_first", None)
        relevant = result.get("_relevant")
        if relevant is not None:
            result["relevant_count"] = sum(
                row["dataset_id"] in relevant for row in rows
            )
        self.label_cards(
            result, ValidatedSearch(tuple(rows), found.query_sha256)
        )

    def add_facets(self, result):
        """Count labels from the preloaded metadata for the final card IDs."""
        labels = self._facet_metadata
        if labels is None:
            return
        applied = result["applied_conditions"] or {}
        metadata = tuple(
            labels.get(card["dataset_id"], {}) for card in result["cards"]
        )
        if any(metadata) or applied.keys() & set(CATALOG_FIELDS):
            result["facets"] = result_facets(metadata, applied)

    def label_cards(self, result, found):
        """Write the cards with their condition labels and, when the
        reranker reported them, their scores in card order."""
        states = result.get("_condition_states", {})
        parts = result.get("_condition_parts", {})
        result["cards"] = found.cards()
        metadata = self._facet_metadata or {}
        for card in result["cards"]:
            identifier = card["dataset_id"]
            card["condition_status"] = states.get(identifier, "not_checked")
            card["condition_parts"] = parts.get(identifier, {})
            add_card_area(card, metadata.get(identifier, {}))
        scores = result.get("_scores")
        if scores is not None:
            result["rerank_scores"] = [
                scores[card["dataset_id"]] for card in result["cards"]
            ]
