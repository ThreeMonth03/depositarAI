"""Recognize the existing dataset and file-request language wording."""

import re
import unicodedata

POSITIVE_LANGUAGE_CODES = {"中文": "zho", "英文": "eng"}

_LANGUAGE_CONDITION = re.compile(
    r"(英文|英語|英语|中文|華語|华语|漢語|汉语|日文|日語|日语)(?:版本?)?的?\s*"
    r"(?:資料集|资料集|資料|资料|數據|数据)"
    r"|(?:語言|语言)(?:是|為|为|要|限|限定)?\s*(英文|英語|中文|華語|日文)"
    r"|(?:以|用)(英文|英語|中文|日文)(?:撰寫|撰写|寫成|写成|書寫|描述|呈現)"
    r"|\b(english|chinese|mandarin|japanese)(?:-language)?\s+"
    r"(?:datasets?|data|metadata)\b"
    r"|\b(?:datasets?|data)\s+(?:written\s+)?in\s+"
    r"(english|chinese|mandarin|japanese)\b",
    re.IGNORECASE,
)
# Only a whole topic token: "英文能力測驗" is a subject, not a condition.
_LANGUAGE_TOKEN = re.compile(
    r"(?:英文|英語|英语|中文|華語|华语|漢語|汉语|日文|日語|日语"
    r"|english|chinese|mandarin|japanese)(?:-language|版本?)?的?"
    r"(?:資料集|资料集|資料|资料|數據|数据|datasets?|data)?",
    re.IGNORECASE,
)
_DATASET_LANGUAGE_PREFIX = re.compile(
    r"^((?:請|请)?\s*(?:幫我|帮我)?\s*(?:查找|搜尋|搜索|找)\s*)"
    r"(中文|英文)的\s*(?![或和及與与且、])(?=\S)"
)


def condition_names(text):
    return tuple(
        dict.fromkeys(
            next(group for group in match.groups() if group)
            for match in _LANGUAGE_CONDITION.finditer(text)
        )
    )


def has_language_condition(text):
    return bool(_LANGUAGE_CONDITION.search(text))


def has_language_token(text):
    return bool(_LANGUAGE_TOKEN.search(text))


def without_language(topic):
    """Drop whole topic tokens that only name a dataset language."""
    return " ".join(
        token
        for token in topic.split()
        if not _LANGUAGE_TOKEN.fullmatch(unicodedata.normalize("NFKC", token))
    )


def dataset_language(query):
    """Separate an explicit positive language prefix from the topic."""
    if prefix := _DATASET_LANGUAGE_PREFIX.match(query):
        code = POSITIVE_LANGUAGE_CODES[prefix[2]]
        return prefix[1] + query[prefix.end() :], code
    return query, None
