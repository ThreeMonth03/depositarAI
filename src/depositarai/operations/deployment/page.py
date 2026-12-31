"""Public settings of the first HTML, before the website answers."""

from __future__ import annotations

import json
import re
import zlib
from collections.abc import Iterator, Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from depositarai.limits import LIMITS
from depositarai.serialization import compact_json
from depositarai.site import (
    _ADDRESS,
    BUILT_IN,
    Site,
    SiteError,
    page_title,
    read_site,
)

from .proxy_tls_config import html_value
from .site_yaml import SiteYamlError, checked_yaml


def _site_folder(
    options: Sequence[str | Path], section: str, key: str, name: str
):
    import yaml

    for index in range(len(options) - 2, -1, -1):
        flag, file = options[index], options[index + 1]
        if flag not in ("-f", "--values"):
            continue
        try:
            values = yaml.safe_load(checked_yaml(Path(file)))
        except SiteYamlError as error:
            raise SiteError(str(error)) from None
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
    public: dict[str, Any],
) -> bytes:
    """Read the PNG once for both the URL and the mount."""
    page = values.get("page", {})
    if "logo" not in page:
        return b""
    name = page["logo"]
    if not isinstance(name, str) or not name:
        raise SiteError("page.logo: expected a file name beside the YAML")
    key = f"page.logo ({Path(name).name})"
    if not name.endswith(".png"):
        raise SiteError(f"{key}: expected a PNG file ending in .png")
    path = Path(name)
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
    try:
        _validate_png(picture, width)
    except (ValueError, zlib.error):
        raise SiteError(f"{key}: expected a complete, decodable PNG") from None
    digest = sha256(picture).hexdigest()[:8]
    public.update(logo=f"/assets/site-{digest}.png", size=width)
    return picture


# PNG color type, channels and legal sample depths.
_CHANNELS = {
    0: (1, (1, 2, 4, 8, 16)),
    2: (3, (8, 16)),
    3: (1, (1, 2, 4, 8)),
    4: (2, (8, 16)),
    6: (4, (8, 16)),
}


def _chunks(picture: bytes):
    offset = 8
    while offset < len(picture):
        length = int.from_bytes(picture[offset : offset + 4])
        kind = picture[offset + 4 : offset + 8]
        end = offset + 8 + length
        if end + 4 > len(picture) or not re.fullmatch(
            b"[A-Za-z]{2}[A-Z][A-Za-z]", kind
        ):
            raise ValueError
        if zlib.crc32(picture[offset + 4 : end]) != int.from_bytes(
            picture[end : end + 4]
        ):
            raise ValueError
        yield kind, picture[offset + 8 : end]
        offset = end + 4


def _palette(data: bytes, color: int, depth: int, too_late: bool):
    size = len(data) // 3
    if too_late or color in (0, 4) or len(data) % 3:
        raise ValueError
    if not 1 <= size <= (1 << depth if color == 3 else 256):
        raise ValueError
    return size


def _image_data(picture: bytes, color: int, depth: int):
    chunks = iter(_chunks(picture))
    header = next(chunks, None)
    if header is None or len(header[1]) != 13:
        raise ValueError
    palette = 0
    stream = bytearray()
    ended = False
    for kind, data in chunks:
        if kind == b"IEND":
            return _end_image(data, chunks, stream, palette)
        if kind == b"IDAT":
            if ended:
                raise ValueError
            stream.extend(data)
            continue
        if kind == b"PLTE":
            palette = _palette(data, color, depth, bool(stream or palette))
        elif kind[:1].isupper():
            raise ValueError
        ended = bool(stream)
    raise ValueError


def _end_image(
    data: bytes,
    chunks: Iterator[tuple[bytes, bytes]],
    stream: bytearray,
    palette: int,
):
    if data or next(chunks, None):
        raise ValueError
    return stream, palette


def _passes(size: int, interlace: int):
    # Adam7 gives the origin and stride in each direction for each pass.
    if not interlace:
        yield size, size
        return
    for x, y, dx, dy in (
        (0, 0, 8, 8),
        (4, 0, 8, 8),
        (0, 4, 4, 8),
        (2, 0, 4, 4),
        (0, 2, 2, 4),
        (1, 0, 2, 2),
        (0, 1, 1, 2),
    ):
        yield len(range(x, size, dx)), len(range(y, size, dy))


def _predict(method: int, left: int, above: int, corner: int):
    if method < 3:
        return (0, left, above)[method]
    if method == 3:
        return (left + above) // 2
    # Paeth chooses the nearest of the three neighbours, in this order.
    estimate = left + above - corner
    return min((left, above, corner), key=lambda value: abs(value - estimate))


def _indices(row: bytes, above: bytes, width: int, depth: int, palette: int):
    # Indexed pixels pack one or more samples per byte. Undo the filter
    # before checking that each sample names a real palette entry.
    decoded = bytearray()
    for i, value in enumerate(row[1:]):
        left = decoded[i - 1] if i else 0
        corner = above[i - 1] if i else 0
        prediction = _predict(row[0], left, above[i], corner)
        decoded.append((value + prediction) & 255)
    for pixel in range(width):
        bit = pixel * depth
        index = decoded[bit // 8] >> (8 - depth - bit % 8)
        if index & ((1 << depth) - 1) >= palette:
            raise ValueError
    return bytes(decoded)


def _validate_png(picture: bytes, size: int):
    depth, color, compression, filtering, interlace = picture[24:29]
    channels, depths = _CHANNELS.get(color, (0, ()))
    if depth not in depths or compression or filtering or interlace > 1:
        raise ValueError
    stream, palette = _image_data(picture, color, depth)
    if color == 3 and not palette:
        raise ValueError
    passes = [
        (width, height, (width * channels * depth + 7) // 8)
        for width, height in _passes(size, interlace)
    ]
    expected = sum(height * (stride + 1) for _, height, stride in passes)
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(stream, expected + 1)
    if len(pixels) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError
    _scanlines(pixels, passes, color, depth, palette)


def _scanlines(
    pixels: bytes,
    passes: list[tuple[int, int, int]],
    color: int,
    depth: int,
    palette: int,
):
    offset = 0
    for width, height, stride in passes:
        above = bytes(stride)
        for _ in range(height):
            row = pixels[offset : offset + stride + 1]
            if row[0] > 4:
                raise ValueError
            if color == 3 and palette < 1 << depth:
                above = _indices(row, above, width, depth, palette)
            offset += stride + 1


def read_catalog(values: Mapping[str, Any]) -> Site:
    """Read the CKAN site, which the values have as a table or as JSON text."""
    raw = values.get("site")
    if raw and not isinstance(raw, str):
        raw = compact_json(raw).decode()
    return read_site(raw.encode()) if raw else BUILT_IN


def read_page(values: Mapping[str, Any]) -> dict[str, Any]:
    site = read_catalog(values)
    page = values.get("page", {})
    if not isinstance(page, dict):
        raise SiteError("page: expected a table")
    title = page_title(page["title"]) if "title" in page else site.title
    result = {"title": title, "name": site.name, "address": site.address}
    language = page.get("language")
    if "language" in page:
        if language not in ("en", "zh-TW"):
            raise SiteError("page.language: expected en or zh-TW")
        result["language"] = language
    english = language == "en"
    if "description" in page:
        result["description"] = _text(
            page["description"], "description", 300, english
        )
    if "map" in page:
        result["map"] = _map(page["map"])
    if "examples" in page:
        result["examples"] = [
            _text(item, "examples", LIMITS["questionCharacters"], english)
            for item in _list(page, "examples", 3)
        ]
    if "help_lines" in page:
        result["help_lines"] = [
            _line(item, english) for item in _list(page, "help_lines", 6)
        ]
    if "source_code" in page:
        # The website server sends visitors there. The first HTML doesn't.
        _address(page, "page", "source_code")
    _contact(values, result)
    return result


def _address(table: dict[str, Any], section: str, key: str) -> str:
    address = table[key]
    if not isinstance(address, str) or not re.fullmatch(_ADDRESS, address):
        raise SiteError(f"{section}.{key}: expected an HTTPS address")
    return address


def _contact(values: Mapping[str, Any], result: dict[str, Any]):
    operator = values.get("operator", {})
    if not isinstance(operator, dict):
        raise SiteError("operator: expected a table")
    if "security" in operator:
        address = _address(operator, "operator", "security")
        _check_contact("security", address, "https://")
        result["contact"] = address
    elif email := operator.get("email"):
        if not isinstance(email, str) or not re.fullmatch(
            r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+", email
        ):
            raise SiteError("operator.email: expected an email address")
        _check_contact("email", email, "mailto:")
        result["contact"] = "mailto:" + email
    elif result["address"] != BUILT_IN.address:
        result["contact"] = ""


def _check_contact(key: str, value: str, prefix: str):
    # Both contact formats are ASCII. nginx needs room for the whole token.
    limit = 4095 - len("Contact: " + prefix)
    if len(value) > limit:
        raise SiteError(f"operator.{key}: expected at most {limit} characters")


def _text(text: Any, key: str, limit: int, english: bool):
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
    _check_escaped_text(key, text, english)
    return text


def _check_escaped_text(key: str, text: dict[str, str], english: bool):
    for language, value in text.items():
        # A JSON string can grow when it contains quotes or backslashes.
        encoded = html_value(json.dumps(value, ensure_ascii=english))
        if len(encoded.encode()) > 4000:
            allowed = 0
            size = 0
            for char in value:
                size += len(
                    html_value(
                        json.dumps(char, ensure_ascii=english)[1:-1]
                    ).encode()
                )
                if size > 3988:
                    break
                allowed += 1
            raise SiteError(
                f"page.{key}.{language}: expected at most {allowed} "
                "characters with this escaping"
            )


def _list(page: dict[str, Any], key: str, limit: int):
    items = page[key]
    if not isinstance(items, list) or len(items) > limit:
        raise SiteError(f"page.{key}: expected a list of up to {limit} items")
    return items


def _line(item: Any, english: bool):
    if not (
        isinstance(item, dict)
        and item.keys() == {"number", "name"}
        and isinstance(item["number"], str)
        and re.fullmatch(r"\+?[0-9]{2,15}", item["number"])
    ):
        raise SiteError("page.help_lines: expected a quoted number and name")
    return {
        "number": item["number"],
        "name": _text(item["name"], "help_lines", 80, english),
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
