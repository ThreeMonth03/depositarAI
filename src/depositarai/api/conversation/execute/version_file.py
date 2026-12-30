"""Link the version of a file that the question names, or the latest one."""

import asyncio
from collections.abc import Iterable
from datetime import date

from depositarai.api.conversation import cues
from depositarai.api.conversation.catalog_records import condition_metadata
from depositarai.api.conversation.dates.calendar import calendar_text
from depositarai.api.conversation.dates.time import (
    RelativeTime,
    literal_spec,
    relative_literals,
    resolve_relative,
)
from depositarai.api.conversation.format_wording import stated_formats
from depositarai.api.conversation.wire.notice_codes import coded
from depositarai.api.conversation.wire.turn_replies import (
    TurnResponse,
    VersionResource,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.card_fields import MISSING_LINK
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.catalog import catalog_display_metadata
from depositarai.api.shared.config import Settings
from depositarai.catalog.errors import BundleError
from depositarai.catalog.formats import file_urls


def _is_available(settings: Settings, identifier: str, url: str):
    """Check the file behind a catalog version's resource landing page."""
    try:
        metadata = catalog_display_metadata(
            settings.bundle_path, settings.manifest_sha256
        )
    except (BundleError, OSError):
        return None
    resource_id = url.rsplit("/", 1)[-1]
    for entry in metadata.get(identifier, {}).get("resources", ()):
        if str(entry["id"]).casefold() == resource_id:
            return bool(file_urls(entry))
    return None


def _unlinked_notice(version: VersionResource):
    text = f"檔案版本 {version.date} · {version.name}。{MISSING_LINK}。"
    return coded(
        "version_unlinked", text, value=version.name, date=version.date
    )


def _resource_month(text: str, request: TurnRequest):
    try:
        if text in relative_literals(text):
            mode, unit, value = literal_spec(text)
            spec = RelativeTime.model_validate(
                {
                    "kind": "relative",
                    "mode": mode,
                    "unit": unit,
                    "value": value,
                    "text": text,
                }
            )
            context = request.context.model_dump() if request.context else None
            return resolve_relative(spec, context, text)["start"][:7]
        return calendar_text(text).exact
    except ValueError:
        return None


def _known_version_dataset(
    request: TurnRequest, search: RetrievalResponse, operand: str
):
    if request.previous_dataset_ids and cues.resource_version_followup(
        request.query
    ):
        if len(request.previous_dataset_ids) != 1:
            return None
        identifier = request.previous_dataset_ids[0]
        if any(card.dataset_id == identifier for card in search.cards):
            return identifier
        return None
    if operand == "latest" and search.relevant_count == 1:
        return search.cards[0].dataset_id
    return None


def _pick_version(
    versions: Iterable[tuple[date, str, str, str]],
    request: TurnRequest,
    state: SearchState,
    month: str | None,
):
    explicit = stated_formats(request.query)
    group = state.formats
    allowed = explicit or (set(group.include) if group else set())
    excluded = set(group.exclude) if group else set()
    matches = {
        (day, fmt, name, url)
        for day, fmt, name, url in versions
        if fmt
        and (not allowed or fmt in allowed)
        and fmt not in excluded
        and (month is None or day.isoformat()[:7] == month)
    }
    # A newer PDF cannot answer "latest CSV". Without a format choice,
    # the dates alone cannot tell us which file the visitor wants.
    if len({entry[1] for entry in matches}) != 1:
        return None
    newest = max(entry[0] for entry in matches)
    newest_matches = [entry for entry in matches if entry[0] == newest]
    if len(newest_matches) != 1:
        return None
    day, _, name, url = newest_matches[0]
    return VersionResource(name=name, date=day.isoformat(), url=url)


async def version_answer(
    request: TurnRequest, result: TurnResponse, settings: Settings
):
    if result.status != "ok" or result.search is None:
        return result
    operand = cues.resource_version(request.query)
    if not operand or not (
        identifier := _known_version_dataset(request, result.search, operand)
    ):
        return result
    month = None if operand == "latest" else _resource_month(operand, request)
    if operand != "latest" and not month:
        return result
    metadata = await condition_metadata(settings, [identifier])
    versions = metadata.get(identifier, {}).get("dated_versions", ())
    version = _pick_version(versions, request, result.state, month)
    notice = coded(
        "version_unconfirmed",
        "無法從目錄確認哪個檔案是你要的版本，可開啟資料集查看檔案。",
    )
    if version:
        available = await asyncio.to_thread(
            _is_available,
            settings,
            identifier,
            version.url,
        )
        if available:
            notice = "已找到符合條件的檔案版本。"
        else:
            if available is False:
                notice = _unlinked_notice(version)
            version = None
    return result.model_copy(
        update={"version_resource": version, "followup_notice": notice}
    )
