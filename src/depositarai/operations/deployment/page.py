"""Public settings of the first HTML, before the website answers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from depositarai.limits import LIMITS
from depositarai.serialization import compact_json
from depositarai.site import (
    _ADDRESS,
    BUILT_IN,
    SiteError,
    page_title,
    read_site,
)


def _site_folder(
    options: Sequence[str | Path], section: str, key: str, name: str
):
    import yaml

    for index in range(len(options) - 2, -1, -1):
        flag, file = options[index], options[index + 1]
        if flag not in ("-f", "--values"):
            continue
        try:
            values = yaml.safe_load(Path(file).read_bytes())
        except (OSError, yaml.YAMLError):
            raise SiteError(
                f"{section}.{key}: expected readable YAML"
            ) from None
        table = values.get(section) if isinstance(values, dict) else None
        if isinstance(table, dict) and table.get(key) == name:
            return Path(file).resolve().parent
    raise SiteError(f"{section}.{key}: pass its settings file with -f")


def site_path(
    options: Sequence[str | Path], section: str, key: str, name: str
):
    """Resolve only paths inside the folder of the file that supplied them."""
    relative = Path(name)
    error = f"{section}.{key}: expected a path inside the site folder"
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise SiteError(error)
    folder = _site_folder(options, section, key, name)
    path = folder / relative
    try:
        if not path.resolve().is_relative_to(folder):
            raise SiteError(error)
    except (OSError, RuntimeError, ValueError):
        raise SiteError(error) from None
    return path


def read_logo(
    values: Mapping[str, Any],
    options: Sequence[str | Path],
    public: dict[str, Any],
) -> bytes:
    """Read the PNG once for both the URL and the mount."""
    page = values.get("page", {})
    if "logo" not in page:
        return b""
    name = page["logo"]
    if not isinstance(name, str) or not re.fullmatch(r"[\w./-]+", name):
        raise SiteError("page.logo: expected a file name beside the YAML")
    key = f"page.logo ({name})"
    if not name.endswith(".png"):
        raise SiteError(f"{key}: expected a PNG file ending in .png")
    path = site_path(options, "page", "logo", name)
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError
        with path.open("rb") as file:
            picture = file.read(300001)
    except OSError:
        raise SiteError(f"{key}: expected a readable file") from None
    if len(picture) > 300000:
        raise SiteError(f"{key}: expected at most 300 kB")
    signature = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
    if len(picture) < 24 or not picture.startswith(signature):
        raise SiteError(f"{key}: expected a PNG with an IHDR header")
    width = int.from_bytes(picture[16:20])
    height = int.from_bytes(picture[20:24])
    if width != height or not 192 <= width <= 1024:
        raise SiteError(f"{key}: expected a square of 192 to 1024 pixels")
    if not picture.endswith(b"\0\0\0\0IEND\xaeB\x60\x82"):
        raise SiteError(f"{key}: expected a complete PNG file")
    digest = sha256(picture).hexdigest()[:8]
    public.update(logo=f"/assets/site-{digest}.png", size=width)
    return picture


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
        result["description"] = _text(page["description"], "description", 300)
    language = page.get("language")
    if "language" in page:
        if language not in ("en", "zh-TW"):
            raise SiteError("page.language: expected en or zh-TW")
        result["language"] = language
    if "map" in page:
        result["map"] = _map(page["map"])
    if "examples" in page:
        result["examples"] = [
            _text(item, "examples", LIMITS["questionCharacters"])
            for item in _list(page, "examples", 3)
        ]
    if "help_lines" in page:
        result["help_lines"] = [
            _line(item) for item in _list(page, "help_lines", 6)
        ]
    _contact(values, result)
    return result


def _contact(values: Mapping[str, Any], result: dict[str, Any]):
    operator = values.get("operator", {})
    if not isinstance(operator, dict):
        raise SiteError("operator: expected a table")
    if "security" in operator:
        address = operator["security"]
        if not isinstance(address, str) or not re.fullmatch(_ADDRESS, address):
            raise SiteError("operator.security: expected an HTTPS address")
        result["contact"] = address
    elif email := operator.get("email"):
        if not isinstance(email, str) or not re.fullmatch(
            r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+", email
        ):
            raise SiteError("operator.email: expected an email address")
        result["contact"] = "mailto:" + email
    elif result["address"] != BUILT_IN.address:
        result["contact"] = ""


def _text(text: Any, key: str, limit: int):
    if isinstance(text, str):
        text = {"zh": text, "en": text}
    if not (
        isinstance(text, dict)
        and text.keys() == {"zh", "en"}
        and all(
            isinstance(v, str)
            and v.isprintable()
            and 1 <= len(v) <= limit
            and v == v.strip()
            for v in text.values()
        )
    ):
        raise SiteError(
            f"page.{key}: expected text of 1 to {limit} "
            "characters, or such text for zh and en"
        )
    return text


def _list(page: dict[str, Any], key: str, limit: int):
    items = page[key]
    if not isinstance(items, list) or len(items) > limit:
        raise SiteError(f"page.{key}: expected a list of up to {limit} items")
    return items


def _line(item: Any):
    if not (
        isinstance(item, dict)
        and item.keys() == {"number", "name"}
        and isinstance(item["number"], str)
        and re.fullmatch(r"\+?[0-9]{2,15}", item["number"])
    ):
        raise SiteError("page.help_lines: expected a quoted number and name")
    return {
        "number": item["number"],
        "name": _text(item["name"], "help_lines", 80),
    }


def _map(bounds: Any):
    if (
        isinstance(bounds, list)
        and len(bounds) == 4
        and all(type(v) in (int, float) for v in bounds)
    ):
        west, south, east, north = bounds
        if -180 <= west < east <= 180 and -90 <= south < north <= 90:
            return bounds
    raise SiteError("page.map: expected west, south, east, north in degrees")
