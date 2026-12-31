"""Take contact details out of the records of a CKAN site.

The website's image has no SQLite, so this stays apart from `export`.
"""

import re
from html import unescape
from typing import Any

from .metadata import STRING_LIMITS, _clean_unicode

# Contact persons stay out, whatever a site calls the field.
_PERSONAL = re.compile(
    r"contact|maintainer|e-?mail|phone|creator_user_id", re.IGNORECASE
)
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]{1,64}+[@＠][A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)
# International numbers, Taiwanese numbers, and any number after a word such
# as "tel". Document numbers after 第 and parts of links or DOIs stay.
_PHONE = re.compile(
    r"""
    (?<![\w./=-]) \+\d{1,3} (?:[-\ ()]{0,2}\d){7,12} (?![\w-])
    | (?<![\w./=\#-]) (?<!\w:) (?<!第) (?<!第\ )
      (?: 09\d\d[-\ ]?\d{3}[-\ ]?\d{3}
        | \(0\d{1,3}\)\ ?\d{2,4}[-\ ]?\d{3,4}
        | 0[1-9]\d{0,2}-\d{3,4}[-\ ]?\d{3,4}
        | 0[2-8]\d{0,2}\ [2-9]\d{2,3}[-\ ]?\d{4} )
      (?![\w-])
    | (?: (?<=電話) | (?<=手機) | (?<=傳真)
        | (?<=tel) | (?<=fax) | (?<=phone) )
      [:：.〆\ ]{0,3} \(?\d (?:[-()\ ]{0,2}\d){6,11} (?!\w)
    """,
    re.ASCII | re.IGNORECASE | re.VERBOSE,
)

# What a text has where a contact or its end was taken out. An address in an
# unusual form goes with it, and so does a last word that can be incomplete.
_GAP = re.compile(
    r"\0|\[[a-z -]{1,20} removed\]|[!-~]{0,64} ?[@＠] ?[!-~]{0,64}"
    r"|[\d ()+-]{0,20}[!-~]{0,64}\.\.\.\[truncated\]"
)

# The field for the author loses the text after the first sign of a contact.
_LABEL = re.compile(
    r"""(?:聯絡|連絡|行動|服務|辦公|公務|個人|電子)?
      (?:電話|手機|分機|傳真|電郵|郵件|信箱|郵箱|網址|微信)
    | (?<![a-z]) (?: (?:tele|cell)?phone | mobile | tel | fax | ext
        | (?:e-?)?mail(?:to)? | wechat | whatsapp | telegram | skype | orcid
        | (?:line|cell) (?=\s?(?:id\b|:)) | (?-i:LINE)
        | [tmfeohp] (?=\s?[:)]) ) (?![a-z])""",
    re.IGNORECASE | re.VERBOSE,
)
_CHINESE_DIGIT = "[〇○零一二三四五六七八九]"
# A Chinese name beside an address isn't a part of it.
_WORD = r"[^\s()\[\]<>:/@\u3000-\u9fff\uac00-\ud7af]"
_CONTACT = re.compile(
    rf"""{_LABEL.pattern}
    | (?<!{_WORD}) {_WORD}{{1,64}} (?: @
        | (?<=[a-z0-9-]{{2}}) \. (?: com | org | net | edu | gov | mil | int
          | info | io | ac | co | tw | jp | kr | hk | uk | eu | de | fr )
          (?![a-z])
        | \s at \s [a-z0-9-]{{1,64}} (?: \. | \sdot\s ) \w )
    | (?<!\w) (?-i:[a-z0-9._+-]{{1,64}}) \s @ | @
    | [a-z]{{2,9}}:// | www\.
    | (?:(?<![a-z])[a-z]{{1,2}})? (?<!\d) \d (?:[\W_]{{0,3}}\d){{6,}}
    | {_CHINESE_DIGIT} (?:[\W_]{{0,3}}{_CHINESE_DIGIT}){{6,}}""",
    re.IGNORECASE | re.VERBOSE,
)
_TWO_YEARS = re.compile(r"(?:19|20)\d\d[\W_]+(?:19|20)\d\d")
# A sign within brackets or a number doesn't end an entry.
_ENTRY = re.compile(
    r"([,;、\n]*)"
    r"((?:\([^()]{0,200}\)|(?<=\d)[,;、\n](?=\s?\d)|[^,;、\n])+)"
)

# The letters and marks of Arabic and of the scripts of India.
_JOINED = "[\u0620-\u06dc\u06ee-\u06ff\u0750-\u077f\u08a0-\u08e1\u0900-\u0dff]"
# Cleaning keeps a line, which can end an entry, and a joiner inside a word.
_KEPT = re.compile(rf"(\n|(?<={_JOINED})[\u200c\u200d](?={_JOINED}))")


# A title can follow an angle-bracketed address. In a bare address keep
# balanced parentheses together, and never retry a run of ordinary text.
_DESTINATION = (
    r"\((?:<[^<>\n]++>(?:[ \t]++[^()\n]++)?"
    r"|(?:[^()<>\n]++|\([^()\n]*+\))++)\)"
)
_MARKDOWN_LINK = re.compile(
    rf"(?<!\\)(?P<image>!?)\[(?:!\[(?P<alt>[^\[\]\n]*+)\]{_DESTINATION}"
    rf"|(?P<label>[^\[\]\n]*+))\](?P<target>{_DESTINATION})"
)
_STRONG = re.compile(r"(\*\*|__)([^*_]{1,256})\1")


# A bare note such as [試辦](未核定:2025) has no sign of an address.
_ADDRESS = re.compile(r"[/.#?]\w|\([a-z][a-z0-9+.-]*:\w", re.IGNORECASE)


def _link_label(match: re.Match[str]) -> str:
    if not _ADDRESS.search(match["target"]):
        return match[0]
    alt = match["alt"]
    label = (alt if alt is not None else match["label"]).strip()
    if not label:
        return " " if match["image"] or alt is not None else match[0]
    if strong := _STRONG.fullmatch(label):
        label = strong[2]
    # Keep neighbouring Latin words and contact details apart.
    before = match.string[max(0, match.start() - 1) : match.start()]
    after = match.string[match.end() : match.end() + 1]
    if before.isascii() and before.isalnum() and label[0].isascii():
        label = " " + label
    if label[-1].isascii() and (
        after in {"+", "["} or after.isascii() and after.isalnum()
    ):
        label += " "
    return label


def link_labels(text: str) -> str:
    """Keep the labels of complete Markdown links in a reading copy."""
    return _MARKDOWN_LINK.sub(_link_label, text)


def _before_contact(entry: str):
    has_label = _LABEL.search(entry)
    for sign in _CONTACT.finditer(entry):
        if has_label or not _TWO_YEARS.fullmatch(sign[0]):
            entry = re.sub(r"[(\[][^)\]]{0,200}$", "", entry[: sign.start()])
            return entry.rstrip(" -–—:/|#+*&·_(「『《【")
    return entry


def author_name(value: str):
    """Return the names in the field for the author, up to 512 characters.

    A text without a letter before the first contact is no name.
    """
    text = value.encode("utf-8", "replace").decode("utf-8")
    parts = _KEPT.split(unescape(unescape(text)))
    parts[::2] = [_clean_unicode(part, {}) for part in parts[::2]]
    text = "".join(parts)
    text = re.sub(r"\s?[(\[]at[)\]]\s?", "@", text, flags=re.IGNORECASE)
    credit = ""
    for sign, entry in _ENTRY.findall(re.sub(r"<[^<>]*>", " ", text)):
        name = " ".join(_before_contact(entry).split())
        if not re.search(r"[^\W\d_]", name):
            continue
        if credit:
            space = {"、": "、", ",": ", "}.get(sign[-1:], "; ")
            name = credit + space + name
        if len(name) > STRING_LIMITS["person"]:
            break
        credit = name
    return credit


def _without_contacts(value: str, email: str, phone: str):
    # SQLite refuses half of a surrogate pair.
    value = value.encode("utf-8", "replace").decode("utf-8")
    return _PHONE.sub(phone, _EMAIL.sub(email, value))


def citation_text(value: str, *, version: bool = False):
    """Omit contact details without crediting the export's redaction labels."""
    # A numbered edition can look like a phone number. Only accept the
    # entire edition code here, never the same pattern in a person’s name.
    if version and re.fullmatch(r"[0-9]{2}-[0-9]{4}-[0-9]{3}", value):
        return value
    clean = _without_contacts(value, "", "").strip()
    if "@" in clean or "...[truncated]" in clean:
        return ""
    if clean != value:
        return clean.strip(" ,;:")
    return clean


def with_gaps(value: str):
    """Put "..." in place of each contact, which never makes a text longer."""
    return _without_contacts(value, "...", "...")


def without_contacts(value: str):
    """Leave out contact details, also those that the catalog removed."""
    return citation_text(value.replace("[email removed]", ""))


def between_contacts(value: str) -> list[str]:
    """Return the pieces of a text that no contact detail interrupts."""
    return _GAP.split(_without_contacts(value, "\0", "\0"))


def public_value(value: Any) -> Any:
    """Drop empty values, contact fields, e-mail addresses and phones."""
    if isinstance(value, str):
        return _without_contacts(
            value, "[e-mail removed]", " [phone number removed]"
        )
    if isinstance(value, list):
        return [public_value(item) for item in value]
    if isinstance(value, dict):
        return {
            public_value(key): author_name(item) or None
            if key == "author" and isinstance(item, str)
            else public_value(item)
            for key, item in value.items()
            if item not in (None, "", [], {}) and not _PERSONAL.search(key)
        }
    return value
