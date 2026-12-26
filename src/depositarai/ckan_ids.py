"""CKAN dataset and resource identifiers."""

import re

UUID_PATTERN = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
CKAN_UUID = re.compile(UUID_PATTERN)
_DOI_START = r"10\.[0-9]{4,9}/"
_DOI_SUFFIX = r"[A-Za-z0-9._/%~+;()-]"
DOI_TEXT = _DOI_START + _DOI_SUFFIX + "+"

# Only a physical line break can join two pieces. A space may introduce
# another word, and the usual query normalization folds both to a space.
_WRAP = r"[ \t]*(?:\r\n?|\n)[ \t]*"
_BREAK = rf"(?:{_WRAP})?"
_WRAPPED_DOI = re.compile(
    rf"10\.{_BREAK}(?:[0-9]{_BREAK}){{4,9}}/{_DOI_SUFFIX}*"
    rf"(?:{_WRAP}(?!{_DOI_START}){_DOI_SUFFIX}+)*"
)


def join_wrapped_dois(text: str):
    return _WRAPPED_DOI.sub(lambda m: "".join(m[0].split()), text)
