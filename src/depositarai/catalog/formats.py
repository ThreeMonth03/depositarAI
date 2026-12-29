"""Per-resource format evidence for condition metadata and projection.

The reranker image does not include this module, so changing these rules
changes the catalog data recipe and the API images, never a model image.
"""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit

from depositarai.ckan_ids import UUID_PATTERN
from depositarai.site import SITE

from .policy import label_order
from .resources import MAX_URL_CHARS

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
# Literal extensions that name one concrete file format. Unlisted suffixes,
# such as split-archive parts (.aa) or unknown ones, prove no format.
EXTENSION_FORMATS = {
    "jpg": "JPEG",
    "tif": "TIFF",
    "htm": "HTML",
    "yml": "YAML",
    **{
        name: name.upper()
        for name in (
            *("7z", "asc", "avi", "bmp", "bz2", "cpg", "csv", "dbf", "doc"),
            *("docx", "dwg", "dxf", "epub", "fasta", "flac", "geojson"),
            *("gif", "gml", "gpkg", "gpx", "gz", "h5", "hdf5", "heic"),
            *("html", "ipynb", "jgw", "jp2", "jpeg", "json", "kml", "kmz"),
            *("las", "laz", "m4a", "mat", "md", "mkv", "mov", "mp3", "mp4"),
            *("mpeg", "mpg", "nc", "odp", "ods", "odt", "ogg", "pdf", "png"),
            *("ppt", "pptx", "prj", "qgs", "qgz", "rar", "rmd", "rtf", "sav"),
            *("sbn", "sbx", "shp", "shx", "sqlite", "svg", "tar", "tfw"),
            *("tgz", "tiff", "tsv", "txt", "wav", "webm", "webp", "xls"),
            *("xlsm", "xlsx", "xml", "xz", "yaml", "zip"),
        )
    },
}
_OFFICE_MIME = "APPLICATION/VND.OPENXMLFORMATS-OFFICEDOCUMENT."
_ALIASES = {
    _OFFICE_MIME + "SPREADSHEETML.SHEET": "XLSX",
    _OFFICE_MIME + "WORDPROCESSINGML.DOCUMENT": "DOCX",
    _OFFICE_MIME + "PRESENTATIONML.PRESENTATION": "PPTX",
    "SHAPEFILE": "SHP",
    "EXCEL 2007": "XLSX",
    "EXCEL XLSX": "XLSX",
    "ESRI SHAPEFILE": "SHP",
    "GEOTIFF": "GEOTIFF",
    "GEOTIF": "GEOTIFF",
    "GEOPACKAGE": "GPKG",
    "GEOPDF": "PDF",
    "DBASE": "DBF",
    "MARKDOWN": "MD",
    "APPLICATION/VND.RAR": "RAR",
    "APPLICATION/X-RAR-COMPRESSED": "RAR",
    "APPLICATION/X-7Z-COMPRESSED": "7Z",
    "AUDIO/X-WAV": "WAV",
    "AUDIO/WAV": "WAV",
    "AUDIO/MPEG": "MP3",
    "VIDEO/MP4": "MP4",
    "VIDEO/X-MSVIDEO": "AVI",
    "IMAGE/HEIC": "HEIC",
    "NETCDF": "NC",
    "APPLICATION/X-NETCDF": "NC",
    "PLAIN TEXT": "TXT",
    "TEXT/PLAIN": "TXT",
    "TEXT/CSV": "CSV",
    "APPLICATION/CSV": "CSV",
    "APPLICATION/PDF": "PDF",
    "APPLICATION/JSON": "JSON",
    "APPLICATION/GEO+JSON": "GEOJSON",
    "APPLICATION/GEOJSON": "GEOJSON",
    "APPLICATION/ZIP": "ZIP",
    "APPLICATION/X-ZIP-COMPRESSED": "ZIP",
    "APPLICATION/GZIP": "GZ",
    "APPLICATION/X-GZIP": "GZ",
    "APPLICATION/X-TAR": "TAR",
    "APPLICATION/GEOPACKAGE+SQLITE3": "GPKG",
    "APPLICATION/MSWORD": "DOC",
    "APPLICATION/VND.MS-EXCEL": "XLS",
    "IMAGE/JPEG": "JPEG",
    "IMAGE/JPG": "JPEG",
    "IMAGE/PNG": "PNG",
    "IMAGE/TIFF": "TIFF",
    "IMAGE/GEOTIFF": "GEOTIFF",
    "TEXT/HTML": "HTML",
    "TEXT/MARKDOWN": "MD",
    "TEXT/TAB-SEPARATED-VALUES": "TSV",
    "TEXT/XML": "XML",
    "APPLICATION/XML": "XML",
}
_CONTAINERS = frozenset(
    {"ZIP", "7Z", "RAR", "TAR", "TGZ", "KMZ", "GZ", "BZ2", "XZ"}
)
_STREAM_COMPRESSION = frozenset({"br", "bz2", "gz", "lz", "lzma", "xz", "z"})
_GENERIC_MIME = frozenset({"TEXT/PLAIN"})

# Identifier resolvers and web archives: the path names a record or another
# URL, never the file this host sends.
_RESOLVER_HOSTS = frozenset(
    {"doi.org", "dx.doi.org", "hdl.handle.net", "web.archive.org"}
)
_EMBEDDED_URL = re.compile(r"://|/https?:")
_SITE = urlsplit(SITE.address)
_LOCALE = re.escape(_SITE.path) + r"(?:/[A-Za-z]{2}(?:_[A-Za-z]{2})?)?"
_UPLOAD_PATH = re.compile(
    _LOCALE + r"/dataset/[^/]+/resource/" + UUID_PATTERN + r"/download/([^/]+)"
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
    # Viewer paths only: My Maps KML/KMZ exports (/maps/d/kml),
    # thumbnails, tiles and API paths under /maps are downloads.
    (
        "map",
        ("www.google.com", "google.com"),
        r"/maps/?|/maps/(?:@|(?:place|search|dir)/).*"
        r"|/maps/(?:d/(?:u/[0-9]+/)?(?:viewer|edit|embed)|embed)/?",
    ),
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
        (_SITE.netloc,),
        _LOCALE + r"/dataset/[^/]+(?:/resource/" + UUID_PATTERN + r")?/?",
    ),
    ("dataset_page", ("pid.depositar.io",), r"/ark:[0-9]+/[a-z0-9]+/?"),
)
_LINKS = tuple(
    (kind, frozenset(hosts), re.compile(path))
    for kind, hosts, path in _LINK_RULES
)


def literal_extension(value: Any):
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


def web_url(url: Any):
    """Split a well-formed http(s) URL without credentials, or return None."""
    # Publishers do write a space in a path, and a browser opens such a link.
    if not isinstance(url, str) or re.search(r"[^\S ]|[\x00-\x1f\x7f\\]", url):
        return None
    try:
        parts = urlsplit(url)
        if parts.port is not None and not 0 <= parts.port <= 65535:
            raise ValueError("Port out of range 0-65535")
    except (TypeError, ValueError):
        return None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or " " in parts.netloc
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    return parts


def _suffixes(name: str):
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


def _external_file_name(parts: SplitResult, values: tuple[str, ...]):
    """Whether an external URL's path suffixes name the file it sends.

    Only a suffix that names a file format counts: an unknown one is more
    often a page program (.php5), a repository (d3.js), a version (/v1.2)
    or a record number (zenodo.1234567) than a file, and trusting it would
    make the resource's extensions look complete.
    """
    return (
        bool(values)
        and values[0] in EXTENSION_FORMATS
        and parts.hostname not in _RESOLVER_HOSTS
        and not _EMBEDDED_URL.search(unquote(parts.path).lower())
    )


def decode_upload(segment: str):
    """Decode a download name for lookup and display, outside recipe 6."""
    for depth in range(6):
        # CKAN can cut a stored name at 100 characters, even within an escape.
        if len(segment) == 100:
            return ""
        if "%" not in segment:
            return unicodedata.normalize("NFKC", segment)
        if depth == 5:
            break
        try:
            segment = unquote(segment, errors="strict")
        except UnicodeDecodeError:
            return ""
    return ""


def file_extensions(url: Any):
    """Literal extensions named by a resource URL path, last part first.

    Only the path is read: never the host, query, fragment or a MIME type.
    A platform upload names its stored file, so any suffix counts and its
    tuple may be empty. An external path is trusted only when its last
    suffix is in EXTENSION_FORMATS, outside identifier resolvers and web
    archives. Return None when no file name is trusted.
    """
    parts = web_url(url)
    if parts is None:
        return None
    upload = (
        _UPLOAD_PATH.fullmatch(parts.path)
        if parts.hostname == _SITE.netloc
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
    if upload or _external_file_name(parts, values):
        return values
    return None


def link_kind(url: Any):
    """Name a recognized public web page that is not a downloadable file.

    Rules match an exact host and path shape. Unrecognized pages, file
    previews and shared folders return None: unknown, never a guess.
    """
    parts = web_url(url)
    if parts is None:
        return None
    return _page_kind(parts)


def _page_kind(parts: SplitResult):
    for kind, hosts, path in _LINKS:
        if parts.hostname in hosts and path.fullmatch(parts.path or "/"):
            return kind
    return None


def _is_web_page(parts: SplitResult) -> bool:
    # A CKAN upload can itself be an HTML file.
    if parts.hostname == _SITE.netloc and _UPLOAD_PATH.fullmatch(parts.path):
        return False
    # A download named in the query can be the destination after sign-in.
    path = unquote(parts.path).casefold().rstrip("/")
    name = path.rsplit("/", 1)[-1]
    if name.endswith((".htm", ".html", ".xhtml")):
        return True
    return (
        re.fullmatch(r"(?:log|sign)[_-]?in(?:\.(?:php|asp|aspx|jsp))?", name)
        is not None
    )


def file_url(url: Any, *, recipe_version: int | None = None):
    """Return a possible file link, or None for a known page or bad URL."""
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS:
        return None
    value = url.strip()
    parts = web_url(value)
    if parts and _page_kind(parts) is None:
        # Recipe 4 counted HTML and sign-in pages as possible files.
        if recipe_version != 4 and _is_web_page(parts):
            return None
        return value.replace(" ", "%20")
    return None


def alternate_urls(resource: Mapping[str, Any]):
    """Read CKAN's other links in field order, with None for gaps."""
    return tuple(
        url if isinstance(url, str) and len(url) <= MAX_URL_CHARS else None
        for field in ("original_url", "ckan_url", "cache_url")
        for url in (resource.get(field),)
    )


def file_urls(
    resource: Mapping[str, Any], *, recipe_version: int | None = None
):
    """Return possible file links, excluding known pages and invalid URLs."""
    urls = (resource.get("url"), *resource.get("alternate_urls", ()))
    return tuple(
        link
        for url in urls
        if (link := file_url(url, recipe_version=recipe_version))
    )


def canonical_format(declared: str):
    """Resolve a concrete format from the alias and extension whitelist."""
    token = declared.strip().upper().removeprefix(".")
    if "/" in token:
        token = token.partition(";")[0].strip()
    return _ALIASES.get(token) or EXTENSION_FORMATS.get(token.lower())


def extension_format(values: Sequence[str] | None):
    """Name a file's outer format, leaving compressed pairs unresolved."""
    if not values:
        return None
    inner = values[1].split(".")[0] if len(values) > 1 else None
    if values[0] in _STREAM_COMPRESSION and inner in EXTENSION_FORMATS:
        return None
    return EXTENSION_FORMATS.get(values[0])


def _format_conflict(
    declared: str | None,
    extension: str | None,
    mimetype: str,
    content: str | None,
):
    if not declared or not extension or declared == extension:
        return False
    if {declared, extension} <= {"TIFF", "GEOTIFF"}:
        return False
    if (declared in _CONTAINERS) != (extension in _CONTAINERS):
        return False
    mime = mimetype.partition(";")[0].strip().upper()
    mime_format = canonical_format(mime)
    if mime_format == "GEOTIFF":
        mime_format = "TIFF"
    return extension == content or (
        mime not in _GENERIC_MIME and extension == mime_format
    )


def declared_format(evidence: Mapping[str, Any]):
    """Return the publisher's label, unless the file contradicts it."""
    declared = evidence["declared"].strip()
    if evidence.get("conflict") or not declared:
        return None
    return canonical_format(declared) or declared


def display_format(evidence: Mapping[str, Any]):
    """Choose a card label while retaining the original evidence separately."""
    return declared_format(evidence) or extension_format(
        evidence["extensions"]
    )


def format_labels(document: Mapping[str, Any], metadata: Mapping[str, Any]):
    """Keep the public labels, replacing only signs settled by a reading."""
    labels = list(document["resource_formats"])
    evidence = metadata.get("resource_evidence") or ()
    readings = [
        entry
        for entry in evidence
        if entry["content"] and format_reason(entry)
    ]
    if not readings:
        return labels
    confirmed = {entry["content"] for entry in readings}
    # Another file can still supply the suffix as a genuine label.
    shown = {display_format(entry) for entry in evidence}
    superseded = {extension_format(entry["extensions"]) for entry in readings}
    return sorted(
        (set(labels) - (superseded - shown)) | confirmed,
        key=label_order,
    )


def format_reason(entry: Mapping[str, Any]):
    """Explain a disagreement using only canonical formats."""
    declared = canonical_format(entry["declared"])
    extension = extension_format(entry["extensions"])
    if not declared or not extension or declared == extension:
        return None
    if content := entry["content"]:
        return {"reason": "read", "format": content}
    if entry.get("conflict"):
        reason = "conflict"
    elif extension in _CONTAINERS and declared not in _CONTAINERS:
        reason = "archive"
    else:
        return None
    return {"reason": reason, "format": extension, "declared": declared}


def format_evidence(
    resource: Mapping[str, Any],
    content_format: str | None = None,
    *,
    for_index: bool = False,
):
    """Return one resource's format evidence, one entry per source.

    :param resource: a normalized catalog resource with ``format`` and
        ``url`` text.
    :param content_format: ``CSV`` or ``PDF`` when the pinned extractor read
        this resource's content as that format, else None.
    :param for_index: retain the recipe's original choice of indexed label.
    :return: ``declared`` CKAN text, ``extensions`` (None without a trusted
        file name), ``link`` kind or None, and ``content`` or None.
    """
    mimetype = resource.get("mimetype", "")
    if (
        not isinstance(resource.get("format"), str)
        or not isinstance(mimetype, str)
        or not isinstance(resource.get("url"), str)
        or content_format not in (None, "CSV", "PDF")
    ):
        raise ValueError("invalid resource format evidence input")
    extensions = file_extensions(resource["url"])
    result = {
        "declared": resource["format"],
        "extensions": None if extensions is None else list(extensions),
        "link": link_kind(resource["url"]),
        "content": content_format,
    }
    declared = canonical_format(result["declared"])
    # The stored labels belong to the frozen recipe. At serving time the
    # reader confirms the declaration even against a matching MIME and suffix.
    if (for_index or content_format != declared) and _format_conflict(
        declared,
        extension_format(extensions),
        mimetype,
        content_format,
    ):
        result["conflict"] = True
    return result
