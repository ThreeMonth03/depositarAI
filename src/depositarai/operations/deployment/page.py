"""Public settings of the first HTML, before the website answers."""

from collections.abc import Mapping
from typing import Any

from depositarai.serialization import compact_json
from depositarai.site import BUILT_IN, SiteError, page_title, read_site


def read_page(values: Mapping[str, Any]) -> dict[str, Any]:
    raw = values.get("site")
    if raw and not isinstance(raw, str):
        raw = compact_json(raw).decode()
    site = read_site(raw.encode()) if raw else BUILT_IN
    page = values.get("page", {})
    if not isinstance(page, dict):
        raise SiteError("page: expected a table")
    title = page_title(page["title"]) if "title" in page else site.title
    result = {"title": title, "name": site.name, "address": site.address}
    if "description" in page:
        text = page["description"]
        if isinstance(text, str):
            text = {"zh": text, "en": text}
        if not (
            isinstance(text, dict)
            and text.keys() == {"zh", "en"}
            and all(
                isinstance(v, str)
                and v.isprintable()
                and 1 <= len(v) <= 300
                and v == v.strip()
                for v in text.values()
            )
        ):
            raise SiteError(
                "page.description: expected text of 1 to 300 "
                "characters, or such text for zh and en"
            )
        result["description"] = text
    return result
