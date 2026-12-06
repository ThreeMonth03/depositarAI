"""Bounded resource context and per-resource format evidence.

Shared by the catalog, retrieval, condition predicates and public cards.
"""

import re
import unicodedata
from urllib.parse import quote, unquote, urlsplit


MAX_RESOURCES = 3
MAX_COLUMNS = 32
MAX_COLUMN_CHARS = 128
MAX_COLUMN_TOTAL_CHARS = 2048
MAX_EXCERPT_CHARS = 320
MAX_RESOURCE_NAME_CHARS = 160
MAX_INDEX_TEXT_CHARS = 8192
MAX_URL_CHARS = 2048

_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CONTEXT_FIELDS = {
    "resource_id",
    "name",
    "format",
    "url",
    "columns",
    "excerpt",
}
_ENRICHMENT_FIELDS = {
    "context",
    "index_text",
    "profile_sha256",
    "source_manifest_sha256",
    "content_sha256",
    "extractor_image_id",
    "extractor_source_sha256",
    "acquired_at",
    "truncated",
}


def _text(value, maximum, *, required=False):
    if (
        type(value) is not str
        or len(value) > maximum
        or (required and not value.strip())
        or unicodedata.normalize("NFKC", value) != value
        or "@" in value
        or any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value
        )
    ):
        raise ValueError("invalid resource context text")
    return value


def _uuid(value):
    if type(value) is not str or _UUID.fullmatch(value) is None:
        raise ValueError("invalid resource UUID")
    return value


def _sha256(value):
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError("invalid resource provenance digest")
    return value


def resource_url(dataset_url, resource_id):
    """Return the canonical public CKAN landing URL, never a download URL."""
    _uuid(resource_id)
    _text(dataset_url, MAX_URL_CHARS, required=True)
    parsed = urlsplit(dataset_url)
    prefix = "/dataset/"
    slug = parsed.path[len(prefix) :] if parsed.path.startswith(prefix) else ""
    try:
        decoded = unquote(slug, errors="strict")
    except UnicodeError as error:
        raise ValueError("invalid dataset landing URL") from error
    if (
        parsed.scheme != "https"
        or parsed.netloc != "data.depositar.io"
        or parsed.query
        or parsed.fragment
        or not slug
        or "/" in slug
        or decoded in {".", ".."}
        or quote(decoded, safe="") != slug
        or not dataset_url.isascii()
    ):
        raise ValueError("invalid dataset landing URL")
    result = dataset_url + "/resource/" + resource_id
    if len(result) > MAX_URL_CHARS:
        raise ValueError("resource landing URL exceeds limit")
    return result


def validate_resource_context(value):
    """Validate the closed public schema; return an independent JSON copy."""
    if type(value) is not list or len(value) > MAX_RESOURCES:
        raise ValueError("invalid resource context list")
    output = []
    identifiers = []
    for item in value:
        if type(item) is not dict or set(item) != _CONTEXT_FIELDS:
            raise ValueError("invalid resource context fields")
        identifier = _uuid(item["resource_id"])
        name = _text(item["name"], MAX_RESOURCE_NAME_CHARS)
        file_format = item["format"]
        if type(file_format) is not str or file_format not in {"CSV", "PDF"}:
            raise ValueError("unsupported resource context format")
        url = _text(item["url"], MAX_URL_CHARS, required=True)
        suffix = "/resource/" + identifier
        if (
            not url.endswith(suffix)
            or resource_url(url[: -len(suffix)], identifier) != url
        ):
            raise ValueError("invalid resource landing URL")
        columns = item["columns"]
        if type(columns) is not list or len(columns) > MAX_COLUMNS:
            raise ValueError("invalid resource columns")
        columns = [
            _text(column, MAX_COLUMN_CHARS, required=True)
            for column in columns
        ]
        if sum(map(len, columns)) > MAX_COLUMN_TOTAL_CHARS:
            raise ValueError("resource columns exceed total limit")
        excerpt = _text(item["excerpt"], MAX_EXCERPT_CHARS)
        if (file_format == "CSV" and (excerpt or not columns)) or (
            file_format == "PDF" and (columns or not excerpt.strip())
        ):
            raise ValueError("resource context disagrees with its format")
        output.append(
            {
                "resource_id": identifier,
                "name": name,
                "format": file_format,
                "url": url,
                "columns": columns,
                "excerpt": excerpt,
            }
        )
        identifiers.append(identifier)
    if identifiers != sorted(set(identifiers)):
        raise ValueError("resource contexts must have unique sorted UUIDs")
    return output


def validate_enrichment_resources(value):
    """Validate sealed private provenance and its exact public projection."""
    if type(value) is not list or len(value) > MAX_RESOURCES:
        raise ValueError("invalid resource enrichment list")
    if any(
        type(item) is not dict or set(item) != _ENRICHMENT_FIELDS
        for item in value
    ):
        raise ValueError("invalid resource enrichment fields")
    contexts = validate_resource_context([item["context"] for item in value])
    output = []
    for item, context in zip(value, contexts):
        index_text = _text(
            item["index_text"], MAX_INDEX_TEXT_CHARS, required=True
        )
        if (
            context["format"] == "CSV"
            and index_text != " ".join(context["columns"])
        ) or (
            context["format"] == "PDF"
            and context["excerpt"] != index_text[:MAX_EXCERPT_CHARS]
        ):
            raise ValueError(
                "resource index text disagrees with public context"
            )
        image = item["extractor_image_id"]
        if type(image) is not str or not image.startswith("sha256:"):
            raise ValueError("invalid resource extractor image")
        _sha256(image[7:])
        if type(item["acquired_at"]) is not int or item["acquired_at"] < 0:
            raise ValueError("invalid resource acquisition time")
        if type(item["truncated"]) is not bool:
            raise ValueError("invalid resource truncation flag")
        copied = {
            "context": context,
            "index_text": index_text,
            "extractor_image_id": image,
            "acquired_at": item["acquired_at"],
            "truncated": item["truncated"],
        }
        for name in (
            "profile_sha256",
            "source_manifest_sha256",
            "content_sha256",
            "extractor_source_sha256",
        ):
            copied[name] = _sha256(item[name])
        output.append(copied)
    return output


# Per-resource format evidence keeps each source separate: the CKAN-declared
# text, literal file extensions from the URL path, a recognized web-page link,
# and the format a pinned extractor read from the resource content.
EVIDENCE_SOURCES = ("declared", "extensions", "link", "content")
LINK_KINDS = (
    "dashboard",
    "dataset_page",
    "document_editor",
    "map",
    "notebook",
    "photo_album",
    "social_post",
    "story_map",
    "video",
)
MAX_EXTENSION_PARTS = 3
MAX_EXTENSION_PART_CHARS = 16
MAX_EXTENSION_CHARS = (
    MAX_EXTENSION_PARTS * MAX_EXTENSION_PART_CHARS + MAX_EXTENSION_PARTS - 1
)
_EXTENSION_PART = re.compile(r"[a-z0-9]{1,%d}" % MAX_EXTENSION_PART_CHARS)
# A path ending in a server program names the program, not the file it sends.
_PAGE_SUFFIXES = frozenset(
    {"action", "ashx", "asp", "aspx", "cfm", "cgi", "do", "jsp", "php", "pl"}
)
_LOCALE = r"(?:/[A-Za-z]{2}(?:_[A-Za-z]{2})?)?"
_UUID_PATH = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
_UPLOAD_PATH = re.compile(
    _LOCALE + r"/dataset/[^/]+/resource/" + _UUID_PATH + r"/download/([^/]+)"
)
_ID = r"[A-Za-z0-9_-]+"
# Exact hosts and path shapes of public pages that are viewed, not
# downloaded. Anything else, including file-sharing pages, stays unknown.
_LINK_RULES = (
    (
        "video",
        ("www.youtube.com", "youtube.com", "m.youtube.com"),
        r"/(?:watch|playlist|(?:shorts|embed|live)/" + _ID + r")/?"
        r"|/(?:channel/|c/|@)[^/]+(?:/[a-z]+)?/?",
    ),
    ("video", ("youtu.be",), r"/" + _ID + r"/?"),
    ("video", ("vimeo.com", "www.vimeo.com"), r"/[0-9]+/?"),
    ("map", ("map.openaerialmap.org",), r"/?"),
    ("map", ("webodm.twgrid.org",), r"/public/task/[0-9a-f-]+/(?:map|3d)/?"),
    ("map", ("www.mapillary.com",), r"/app/?"),
    ("map", ("www.google.com", "google.com"), r"/maps(?:/.*)?"),
    ("map", ("maps.app.goo.gl",), r"/" + _ID + r"/?"),
    ("map", ("goo.gl",), r"/maps/" + _ID + r"/?"),
    ("map", ("www.tgos.tw",), r"/MapSites/Web/Map/\w+\.aspx"),
    ("dashboard", ("public.tableau.com",), r"/(?:views|app/profile)/.+"),
    (
        "dashboard",
        ("public.flourish.studio",),
        r"/(?:visualisation|story)/[0-9]+/?",
    ),
    (
        "story_map",
        ("storymaps.arcgis.com",),
        r"/(?:stories|collections)/[0-9a-f]{32}(?:/.*)?",
    ),
    ("photo_album", ("photos.app.goo.gl",), r"/" + _ID + r"/?"),
    ("photo_album", ("photos.google.com",), r"/(?:share|album)/.+"),
    ("notebook", ("colab.research.google.com",), r"/(?:drive|github)/.+"),
    (
        "document_editor",
        ("docs.google.com",),
        r"/(?:document|spreadsheets|presentation|forms|drawings)/d/"
        + _ID
        + r"/(?:edit|view|viewform|preview)?",
    ),
    ("social_post", ("www.facebook.com", "facebook.com"), r"/.+"),
    (
        "dataset_page",
        ("data.depositar.io",),
        _LOCALE + r"/dataset/[^/]+(?:/resource/" + _UUID_PATH + r")?/?",
    ),
    ("dataset_page", ("pid.depositar.io",), r"/ark:[0-9]+/[a-z0-9]+/?"),
)
_LINKS = tuple(
    (kind, frozenset(hosts), re.compile(path))
    for kind, hosts, path in _LINK_RULES
)


def literal_extension(value):
    """Return one canonical literal file extension or raise ``ValueError``.

    Canonical form is lowercase ASCII without the leading dot, e.g.
    ``csv.gz``: one to three dot-separated parts of 1-16 letters or digits.
    """
    if type(value) is not str or len(value) > 4 * MAX_EXTENSION_CHARS:
        raise ValueError("invalid file extension")
    text = unicodedata.normalize("NFKC", value).strip().lower()
    parts = text.removeprefix(".").split(".")
    if len(parts) > MAX_EXTENSION_PARTS or not all(
        _EXTENSION_PART.fullmatch(part) for part in parts
    ):
        raise ValueError("invalid file extension")
    return ".".join(parts)


def _web_url(url):
    """Split a well-formed http(s) URL without credentials, or return None."""
    try:
        parts = urlsplit(url)
        parts.port
    except (TypeError, ValueError):
        return None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    return parts


def _suffixes(name):
    """Trailing literal extensions of one file name, last part first."""
    pieces = unicodedata.normalize("NFKC", name).strip().split(".")
    values = []
    for index in range(len(pieces) - 1, 0, -1):
        part = pieces[index].lower()
        if (
            len(values) == MAX_EXTENSION_PARTS
            or not _EXTENSION_PART.fullmatch(part)
            or not ".".join(pieces[:index]).strip()
        ):
            break
        values.append(part + ("." + values[-1] if values else ""))
    return tuple(values)


def file_extensions(url):
    """Literal extensions named by a resource URL path, last part first.

    Only the path is read: never the host, query, fragment or a MIME type.
    A platform upload names its stored file, so its tuple may be empty. An
    external path is trusted only when its last segment has an extension
    that is not a server program. Return None when no file name is trusted.
    """
    parts = _web_url(url)
    if parts is None:
        return None
    upload = (
        _UPLOAD_PATH.fullmatch(parts.path)
        if parts.hostname == "data.depositar.io"
        else None
    )
    segment = upload.group(1) if upload else parts.path.rsplit("/", 1)[-1]
    try:
        name = unquote(segment, errors="strict")
    except UnicodeError:
        return None
    if "/" in name or "\\" in name:
        return None
    values = _suffixes(name)
    if upload:
        return values
    if not values or values[0] in _PAGE_SUFFIXES:
        return None
    return values


def link_kind(url):
    """Name a recognized public web page that is not a downloadable file.

    Rules match an exact host and path shape. Unrecognized pages, file
    previews and shared folders return None: unknown, never a guess.
    """
    parts = _web_url(url)
    if parts is None:
        return None
    for kind, hosts, path in _LINKS:
        if parts.hostname in hosts and path.fullmatch(parts.path or "/"):
            return kind
    return None


def format_evidence(resource, content_format=None):
    """Return one resource's format evidence, one entry per source.

    :param resource: a normalized catalog resource with ``format`` and
        ``url`` text.
    :param content_format: ``CSV`` or ``PDF`` when the pinned extractor read
        this resource's content as that format, else None.
    :return: ``declared`` CKAN text, ``extensions`` (None without a trusted
        file name), ``link`` kind or None, and ``content`` or None.
    """
    if (
        not isinstance(resource.get("format"), str)
        or not isinstance(resource.get("url"), str)
        or content_format not in (None, "CSV", "PDF")
    ):
        raise ValueError("invalid resource format evidence input")
    extensions = file_extensions(resource["url"])
    return {
        "declared": resource["format"],
        "extensions": None if extensions is None else list(extensions),
        "link": link_kind(resource["url"]),
        "content": content_format,
    }
