"""Check local polarity around file operands with a closed cue vocabulary."""

import re

from pydantic import ValidationError

from ..file_edits import FormatConflict, apply_format_edit, format_word_values
from ..file_grounding import (
    EXTENSION_LIST,
    FORMAT_WORD,
    LIST_SEPARATOR,
    STANDALONE_SUFFIX,
    file_evidence_text,
    format_evidence,
    literal_format_patch,
    split_clauses,
    stated_formats,
)
from ..wire_types import SearchState

_NEGATIVE = (
    r"\b(?:except(?:\s+for)?|other\s+than|rather\s+than|minus|without|"
    r"excluding|exclude|omit|skip|no|neither|nor|anything but|do not require|"
    r"don[’']t require|(?<!whether\sor\s)not(?!\s+(?:only|just)\b))\b|"
    r"排除(?:清[單单])?(?:[換换改][成為为])?|除外|除了|不含|不要(?!只)|"
    r"不包括|不需要|不用|不必|[无無]需|去掉|略[過过]"
)
_WITHDRAW = (
    r"\b(?:(?:do not|don[’']t)\s+exclude|drop|remove|withdraw|undo|lift|"
    r"forget(?:\s+about)?|instead\s+of|"
    r"in\s+place\s+of|trade)\b|(?:撤[回銷销掉]|移除|拿掉|取消)(?:\s*排除)?|"
    r"不(?:要|用|必)\s*排除|[刪删](?:除|掉)"
)
_LEAD = re.compile(
    rf"(?:(?P<negative>{_NEGATIVE})|(?P<withdraw>{_WITHDRAW}))"
    r"\s*(?:(?:the|any|all|of|files?|extensions?|suffixes?)\s+|副[檔档]名\s*)*$",
    re.I,
)
_TAIL = re.compile(
    r"^\s*(?:(?:files?|format|suffix|extension|filters?)\s+|[檔档]案?|文[檔档]|"
    r"格式|副[檔档]名)*\s*(?:(?P<withdraw>(?:先|就)?不(?:用|要|必)\s*排除|"
    r"\b(?:removed|dropped|withdrawn|(?:\w+\s+)*?come\s+off|"
    r"no\s+longer\s+(?:needed|required|wanted))\b|(?:(?:的)?(?:[篩筛][選选]|"
    r"限制|[條条]件)\s*)?(?:取消|拿掉|撤回|撤掉|不要了|不用了))|"
    r"(?P<negative>\b(?:(?:is|are|to\s+be)\s+)?"
    r"(?:not\s+(?:needed|required|wanted|included|necessary)|excluded|"
    r"unnecessary|left\s+out|omitted|out)\b|(?:isn|aren)[’']t\s+(?:needed|"
    r"required|wanted|necessary)\b|(?:先|就|也|都)?"
    r"(?:不[用要必選选](?!了)|除外|免用|排除)|"
    r"[以之]外))",
    re.I,
)
_LIST = re.compile(rf"{LIST_SEPARATOR}|\s*跟\s*", re.I)
_CONCESSIVE = re.compile(r"^\s*(?:以外|之外)?[，,]?\s*(?:也|[還还])要")
_OUTSIDE = re.compile(r"\s*[以之]外")
_ONLY_FORMAT = re.compile(
    rf"(?:不需要|不必|[无無]需)\s*(?P<format>{FORMAT_WORD.pattern})\s*[以之]外",
    re.I,
)
_EXCEPTION = re.compile(r"\s*(?:except|other\s+than|rather\s+than|除了)", re.I)
_PLURAL_TAIL = re.compile(r"都|\b(?:are|both)\b", re.I)
_OPTIONAL = re.compile(
    r"(?:\bwhether\s+or\s+not|\bregardless\s+of(?:\s+whether)?|"
    r"\bno\s+matter\s+(?:if|whether)|不[論论管]|無論|无论)"
    r"(?:\s*(?:there\s+(?:is|are)|an?|the|any|有沒有|有没有))*\s*$",
    re.I,
)


def _tokens(text, field):
    if field == "formats":
        for token in FORMAT_WORD.finditer(text):
            yield token.span(), format_word_values(token[0])
    else:
        yield from _suffix_tokens(text)


def _suffix_tokens(text):
    listed = tuple(
        match
        for match in EXTENSION_LIST.finditer(text)
        if not _LEAD.fullmatch(match["values"])
    )
    for token in listed:
        yield (
            token.span("values"),
            tuple(
                value.removeprefix(".")
                for value in _LIST.split(token["values"])
            ),
        )
    for token in STANDALONE_SUFFIX.finditer(text):
        if not any(a.start() <= token.start() < a.end() for a in listed):
            yield token.span(), (token[0][1:],)


_KEEP_TAIL = re.compile(r"^\s*(?:留[著着]|保留|\bkept\b)", re.I)


def _member_cue(after, leading, has_next):
    if _KEEP_TAIL.match(after):
        return None
    if has_next and _LEAD.search(after):
        return leading
    tail = _TAIL.match(after)
    if (
        tail
        and leading
        and leading.lastgroup == "negative"
        and _OUTSIDE.match(after)
    ):
        return None  # 不需要 PDF 以外的格式 allows PDF.
    if tail and leading and leading.lastgroup == "withdraw":
        return leading  # 取消 ZIP 排除 withdraws an exclusion.
    return tail or leading


def file_polarities(query, field):
    """Return names scoped by exclusion or withdrawal cues."""
    text = file_evidence_text(query, field)
    tokens = sorted(_tokens(text, field))
    negative, withdrawn = set(), set()
    for index, cue in _token_cues(text, tokens):
        group = negative if cue.lastgroup == "negative" else withdrawn
        group.update(tokens[index][1])
    return negative, withdrawn


def _token_cues(text, tokens):
    leading = None
    for index, ((start, end), _) in enumerate(tokens):
        before = text[tokens[index - 1][0][1] if index else 0 : start]
        next_start = (
            tokens[index + 1][0][0] if index + 1 < len(tokens) else len(text)
        )
        after = text[end:next_start]
        lead = _LEAD.search(before)
        if _concessive_inclusion(lead, after):
            continue
        if (
            lead
            or not _LIST.fullmatch(before)
            or _exception_ends(leading, before)
        ):
            leading = lead
        if cue := _member_cue(after, leading, index + 1 < len(tokens)):
            yield index, cue
        if cue and cue is not leading and _PLURAL_TAIL.search(cue[0]):
            yield from _listed_before(text, tokens, index, cue)


def _concessive_inclusion(lead, after):
    return _CONCESSIVE.match(after) and (
        lead and lead[0].lstrip().startswith("除了") or _OUTSIDE.match(after)
    )


def _listed_before(text, tokens, index, cue):
    # "CSV 或 PDF 都不要" and "CSV and PDF are not needed" cover the list.
    while index and _LIST.fullmatch(
        text[tokens[index - 1][0][1] : tokens[index][0][0]]
    ):
        index -= 1
        yield index, cue


def listed_with(query, members):
    """Return formats written in one list with any of the given members."""
    text = file_evidence_text(query, "formats")
    runs, previous = [], None
    for (start, end), values in sorted(_tokens(text, "formats")):
        if previous is None or not _LIST.fullmatch(text[previous:start]):
            runs.append(set())
        runs[-1].update(values)
        previous = end
    return {value for run in runs if run & set(members) for value in run}


def optional_formats(query):
    """Return formats named only as optional, as in "whether or not JSON"."""
    text = file_evidence_text(query, "formats")
    return {
        value
        for (start, _), values in _tokens(text, "formats")
        if _OPTIONAL.search(text, 0, start)
        for value in values
    }


def formats_excepted_from_negation(query):
    """Read the allowed format in clauses such as 不需要 PDF 以外的格式."""
    reader = file_evidence_text(query, "formats")
    return {
        value
        for match in _ONLY_FORMAT.finditer(reader)
        for value in format_word_values(match["format"])
    }


def _exception_ends(leading, before):
    # An exception names one member; a comma then starts the main clause.
    return bool(
        leading
        and _EXCEPTION.match(leading[0])
        and before.strip() in {",", "，"}
    )


_FILTER_CUE = re.compile(
    r"\b(?:only|files?|formats?|downloads?)\b|[檔档]|格式|只", re.I
)
_FILTER_LEAD = re.compile(
    r"(?:\b(?:only|in|as|use|using|need|want)|[用要只])\s*$", re.I
)
# Nouns about a format itself: "NetCDF tools", "CSV parsing errors".
_SUBJECT_HEAD = re.compile(
    r"\s*(?:(?:tool(?:s|ing)?|librar(?:y|ies)|pars(?:ers?|ing)|readers?|"
    r"writers?|convert(?:ers?|ing)|conversion|validat(?:ors?|ion)|"
    r"specifications?|specs?|standards?|schemas?|errors?|bugs?|software|"
    r"plugins?|packages?|compatibility|accessibility|tutorials?)\b|工具|"
    r"[剖解]析|[轉转](?:換|换|譯|译)|規[格範]|规[格范]|[標标]準|[標标]准|"
    r"[錯错][誤误]|函式庫|套件|程式|[軟软]體|[軟软]件|教[學学程]|notebooks?\b)",
    re.I,
)


def format_subjects(text):
    """Return formats that only modify a following subject noun."""
    subjects, filters = set(), set()
    for clause in list(split_clauses(text))[::2]:
        for token in FORMAT_WORD.finditer(clause):
            words = format_word_values(token[0])
            head = _SUBJECT_HEAD.match(clause, token.end())
            notebook_topic = "IPYNB" in words and re.match(
                r"\s+about\b", clause[token.end() :], re.I
            )
            if (head or notebook_topic) and not (
                _FILTER_CUE.search(clause, token.start())
                or _FILTER_LEAD.search(clause, 0, token.start())
            ):
                subjects.update(words)
            else:
                filters.update(words)
    return subjects - filters


def file_polarity_misses(edit, query, field):
    negative, withdrawn = file_polarities(query, field)
    included = getattr(getattr(edit, "include", None), "values", ())
    excluded = getattr(edit, "exclude", ())
    if isinstance(excluded, str):
        excluded = ()
    blocked = (negative | withdrawn).intersection(included)
    blocked.update(withdrawn.intersection(excluded))
    prefix = "." if field == "extensions" else ""
    return [f"{prefix}{value}" for value in sorted(blocked)]


def grounded_format_members(edit, request, sources, quote):
    current = request.state.formats
    included = getattr(edit.include, "values", ())
    excluded = edit.exclude if isinstance(edit.exclude, list) else ()
    inclusion_sources = (
        tuple(
            clause
            for source in sources
            for clause in list(split_clauses(source))[::2]
            if quote in clause
        )
        or (quote,)
        if quote
        else sources
    )
    _, superseded = format_evidence(sources[0])
    if superseded.intersection(included):
        return False
    return set(included) <= (
        set(getattr(current, "include", ()))
        | set().union(*map(stated_formats, inclusion_sources))
    ) and set(excluded) <= (
        set(getattr(current, "exclude", ()))
        | set().union(*map(stated_formats, sources))
    )


def applied_format_clause(clause, plan):
    if plan is None or plan.formats == "keep":
        return False
    try:
        edit = literal_format_patch(clause, SearchState())
        if edit is None:
            return False
        return apply_format_edit(None, edit) == apply_format_edit(
            None, plan.formats
        )
    except (FormatConflict, ValidationError):
        return False
