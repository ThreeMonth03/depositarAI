"""Check local polarity around file operands with a closed cue vocabulary."""

import re
import unicodedata

from pydantic import ValidationError

from search.catalog.formats import canonical_format
from search.planning.conditions import FORMATS

from ..file_edits import (
    REPLACEMENT,
    FormatConflict,
    apply_format_edit,
    format_word_values,
)
from ..file_grounding import (
    _FORMAT_LIST,
    _FORMAT_SCOPE,
    EXTENSION_LIST,
    FORMAT_WORD,
    LIST_SEPARATOR,
    STANDALONE_SUFFIX,
    _bounded_format_text,
    _file_exclusion_evidence,
    extension_filter_operand,
    file_evidence_text,
    format_evidence,
    group_commands,
    literal_format_patch,
    names_extension,
    split_clauses,
    stated_extension,
    stated_formats,
)
from ..wire_types import SearchState

_NEGATIVE = (
    r"\b(?:except(?:\s+for)?|other\s+than|rather\s+than|minus|without|"
    r"excluding|exclude|omit|skip|no|neither|nor|anything but|leave out|"
    r"(?:do not|don[’']t)\s+(?:require|include|use|want|need)|"
    r"(?<!whether\sor\s)not(?!\s+(?:only|just)\b))\b|"
    r"排除(?:清[單单])?(?:[換换改][成為为])?|除外|除了|不含|不要(?!只)|"
    r"不包括|不需要|不用|不必|不收|別(?:給我|用|要)|[无無]需|去掉|略[過过]"
)
_WITHDRAW_VERBS = r"withdraw|remove|undo|lift|cancel|rescind"
_WITHDRAW_CHINESE = r"撤[回銷销掉]|移除|拿掉|取消|解除|(?P<chinese_clear>清除)"
_RESTRICTION_EN = (
    r"restrictions?|limits?|requirements?|rules?|constraints?|"
    r"filters?|exclusions?"
)
_RESTRICTION_ZH = r"限制|限定|[篩筛][選选]|[條条]件|要求|[規规]定|排除"

_WITHDRAW = (
    r"\b(?:(?:do not|don[’']t)\s+exclude|stop\s+excluding|drop|discard|"
    rf"{_WITHDRAW_VERBS}|"
    r"forget(?:\s+about)?|no longer need|no need to exclude|instead\s+of|"
    rf"in\s+place\s+of)\b|(?:{_WITHDRAW_CHINESE})"
    r"(?:\s*(?:排除|只(?:收|要|限)|[僅仅]限))?|"
    r"不(?:要|用|必)\s*排除|免排除|別再限制[為为]|[刪删](?:除|掉)"
)
_LEAD = re.compile(
    rf"(?:(?P<negative>{_NEGATIVE})|(?P<withdraw>{_WITHDRAW})|"
    r"(?P<ambiguous>\b(?:trade|clear)\b))"
    r"\s*(?:(?:the|my|any|all|of|against|on|for|to|only|files?|formats?|"
    rf"extensions?|suffixes?|exclusion|{_RESTRICTION_EN})\s+|"
    rf"(?:對|对|副[檔档]名|格式|{_RESTRICTION_ZH})\s*)*$",
    re.I,
)
_TAIL = re.compile(
    r"^\s*(?:(?:files?|formats?|suffix|extension|filters?)\s+|"
    r"[檔档]案?|文[件檔档]|格式|副[檔档]名)*\s*"
    r"(?:[（(]\s*|[;；]\s*這個請)?"
    r"(?:(?P<withdraw>\bfilters?\s+anymore\b|(?:先|就)?不(?:用|要|必)\s*排除|"
    rf"(?:(?:-only\s+)?(?:{_RESTRICTION_EN})\s+)?"
    r"(?:(?:can|should|must)\s+be\s+|(?:is|are)\s+)?"
    rf"\b(?:please\s+(?:{_WITHDRAW_VERBS}|drop|clear)|"
    r"removed|dropped|withdrawn|lifted|cancel(?:l)?ed|cleared|"
    r"(?:\w+\s+)*?come\s+off|no\s+longer\s+(?:needed|required|wanted))\b|"
    r"(?:[從从](?:接[受纳納]|允[許许]|包含)的副[檔档]名)?"
    rf"(?:的\s*)?(?:(?:[檔档]案|文件)?格式\s*)?"
    rf"(?:[篩筛][選选]|{_RESTRICTION_ZH})?\s*(?:[請请]\s*)?"
    rf"(?:{_WITHDRAW_CHINESE}|不要了|不用了))|"
    r"(?P<negative>\b(?:(?:is|are|to\s+be)\s+)?"
    r"(?:not\s+(?:needed|required|wanted|included|necessary)|excluded|"
    r"unnecessary|left\s+out|omitted|out)\b|(?:isn|aren)[’']t\s+(?:needed|"
    r"required|wanted|necessary)\b|(?:先|就|也|都)?"
    r"(?:不[用要必選选]|不需要|除外|免用|排除)"
    r"(?=\s*(?:[嗎吗呢吧]\s*)?(?:$|[,，、;；。.!?！？)）]))|"
    r"[以之]外))",
    re.I,
)
_LIST = re.compile(rf"{LIST_SEPARATOR}|\s*跟\s*", re.I)
_CONCESSIVE = re.compile(r"^\s*(?:以外|之外)?[，,]?\s*(?:也|[還还])要")
_OUTSIDE = re.compile(r"\s*[以之]外")
_NEGATION = re.compile(_NEGATIVE, re.I)
_EXCEPTION = re.compile(r"\s*(?:except|other\s+than|rather\s+than|除了)", re.I)
_PLURAL_TAIL = re.compile(r"都|\b(?:are|both)\b", re.I)
_RESTRICTION = re.compile(
    rf"\b(?:{_RESTRICTION_EN})\b|{_RESTRICTION_ZH}", re.I
)
_RESTRICTION_TAIL = re.compile(
    rf"^\s*(?:-only\s+|(?:files?\s+)?formats?\s+|的\s*|(?:文件|[檔档]案)?格式\s*)*"
    rf"(?:\b(?:{_RESTRICTION_EN})\b|{_RESTRICTION_ZH})",
    re.I,
)
_COMMAND = re.compile(
    r"(?:^|[,.!?;，。！？；]|\b(?:and|but|then)\b|但(?:是)?|[並并]且|然[後后])"
    r"\s*(?:(?:from the (?:accepted|allowed|included) formats?\s+|"
    r"[從从]?(?:可接受|允[許许]|包含)的格式[裡里中]\s*))?"
    r"\s*(?:(?:please|just|now|(?:can|could|would) you)\s+|"
    r"[請请幫帮先把]\s*)*$",
    re.I,
)
_DIRECT_END = re.compile(
    r"^\s*(?:(?:files?|formats?|[檔档]案|文件|格式)\s*)?"
    r"(?:$|[,.!?;，。！？；]|\b(?:and|but|or)\b|但|或|[吧了])",
    re.I,
)
_RESTATES = re.compile(
    r"(?:\b(?:only|just|use|keep|retain|include|want)\s+(?:the\s+)?|"
    r"(?:[只僅仅](?:要|用|限|收)?|保留|[維维]持|改[要用]|使用|包含)\s*)$",
    re.I,
)
_OPTIONAL = re.compile(
    r"(?:\bwhether\s+or\s+not|\bregardless\s+of(?:\s+whether)?|"
    r"\bno\s+matter\s+(?:if|whether)|不[論论管]|無論|无论)"
    r"(?:\s*(?:there\s+(?:is|are)|an?|the|any|有沒有|有没有))*\s*$",
    re.I,
)
_WIDEN_FORMATS = re.compile(
    r"(?:^|(?:\b(?:but|or|and)\b|但(?:是)?|或(?:者|是)?|[並并]且)\s*)"
    r"(?:(?:任何|各[種种]|其他|其它|[別别]的)\s*(?:[檔档]案|文件|[資资]料)?格式"
    r"\s*(?:都|也|皆|均)?\s*(?:可以|可接受|能接受|行|可)"
    rf"|(?:any(?:\s+other)?|other)\s+{_FORMAT_SCOPE}\s+"
    r"(?:(?:is|are)\s+(?:fine|ok(?:ay)?|acceptable)|will\s+(?:do|work)|works?)"
    r"(?:\s+(?:too|as well))?)$",
    re.I,
)


def widening_format_members(query):
    """Return named formats widened by the last such clause, if present."""
    clauses = list(split_clauses(file_evidence_text(query, "formats")))[::2]
    for index in reversed(range(len(clauses))):
        if _WIDEN_FORMATS.search(clauses[index].strip()):
            return stated_formats(
                " ".join(clauses[: index + 1])
            ) - stated_formats(" ".join(clauses[index + 1 :]))
        if (
            group_commands((clauses[index],), "formats").get("include")
            == "keep"
        ):
            break
    return None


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


_REPLACED_MEMBER = re.compile(rf"\s*(?:{REPLACEMENT})\s*")


_KEEP_TAIL = re.compile(r"^\s*(?:留[著着]|保留|\bkept\b)", re.I)


def _member_cue(after, leading, has_next):
    if _KEEP_TAIL.match(after):
        return None
    if has_next and _LEAD.search(after):
        return leading
    tail = _TAIL.match(after)
    if tail and leading and leading.lastgroup == "withdraw":
        return leading  # 取消 ZIP 排除 withdraws an exclusion.
    return tail or leading


def slot_conflict_polarity(before, after):
    """Read direct polarity as a veto on the role of this single span."""
    lead = _LEAD.search(before)
    if _negated_complement(before, after) or _concessive_inclusion(
        lead, after
    ):
        return None
    cue = _member_cue(after, lead, has_next=False)
    if cue is None:
        return None
    if cue.lastgroup == "negative":
        return "exclude"
    if (
        cue.lastgroup == "ambiguous" or cue["chinese_clear"]
    ) and not _scoped_withdrawal(cue, after):
        return None
    return "withdraw"


_TEXT_EXCLUDE = re.compile(
    r"^(?:exclude\b|without\b|don[’']t\s+use\b|排除|不含|不要|不[選选])",
    re.I,
)
_ANY_WITHDRAWAL = re.compile(r"^lift\s+the\s+$|^取消\s*$", re.I)
_EXCLUDE_WITHDRAWAL = re.compile(r"^stop\s+excluding\b|^撤[銷销]\s*$", re.I)
_UNCERTAIN_FILE = re.compile(
    r"(?:要不要|不要(?:排除|限制))\s*$"
    r"|\b(?:with or without|can[’']t do without|not only)\s+$",
    re.I,
)
_REPEATED_INCLUDE = re.compile(
    r"\b(?:use|include|only)\s+(?:the\s+)?$|(?:使用|包含|只要|[僅仅]限)\s*$",
    re.I,
)
_EXPLICIT_ONLY = re.compile(
    rf"only\s+{_FORMAT_LIST}|{_FORMAT_LIST}\s+only"
    rf"|(?:只要|[僅仅]限)\s*{_FORMAT_LIST}\s*的?",
    re.I,
)


def explicit_only_formats(query):
    """Read a complete only-format wrapper, leaving any subject untouched."""
    text = _bounded_format_text(query)
    if text and _EXPLICIT_ONLY.fullmatch(text.strip(" .!?。")):
        return stated_formats(text)
    return set()


def _named_withdrawal(cue, after):
    if _ANY_WITHDRAWAL.match(cue) and re.match(
        r"\s*(?:restriction\b|格式限制)", after, re.I
    ):
        return "both"
    if _EXCLUDE_WITHDRAWAL.match(cue) and (
        cue.casefold().startswith("stop")
        or re.match(r"\s*(?:的\s*)?排除", after)
    ):
        return "exclude"
    return None


def grounded_file_roles(query, field, *, pending=False):
    """Read only explicit, scoped edits for both the schema and Check."""
    _, _, edits = _read_file_polarities(query, field)
    protected = format_subjects(query) if field == "formats" else ()
    roles = {
        value: role
        for value, role in edits.items()
        if role is not None and value not in protected
    }
    if field == "formats" and not pending:
        roles.update(
            dict.fromkeys(explicit_only_formats(query), ("include_only", None))
        )
    return roles


def file_polarities(query, field):
    """Return names scoped by exclusion or withdrawal cues."""
    negative, withdrawn, _ = _read_file_polarities(query, field)
    return negative, withdrawn


def _read_file_polarities(query, field):
    text = file_evidence_text(query, field)
    tokens = sorted(_tokens(text, field))
    negative, withdrawn, edits = set(), set(), {}
    cues = dict(_token_cues(text, tokens))
    for index, before, after in _token_contexts(text, tokens):
        values = tokens[index][1]
        cue = cues.get(index)
        polarity, role = _file_polarity_event(
            cue, before, after, has_next=index + 1 < len(tokens)
        )
        if polarity == "exclude":
            negative.update(values)
            withdrawn.difference_update(values)
        elif polarity == "withdraw":
            withdrawn.update(values)
            negative.difference_update(values)
        elif polarity == "keep":
            withdrawn.difference_update(values)
            negative.difference_update(values)
        for value in values:
            if _UNCERTAIN_FILE.search(before) or _OPTIONAL.search(before):
                edits[value] = None
            elif cue or polarity:
                edits[value] = _latest_file_role(
                    role, before, edits.get(value)
                )
    if field == "extensions":
        negative.update(_suffix_exclusions(text, tokens))
    return negative, withdrawn, edits


def _latest_file_role(role, before, earlier):
    if (
        role is None
        and earlier
        and (match := _REPEATED_INCLUDE.search(before))
    ):
        only = match[0].strip().lower() in {"only", "只要", "僅限", "仅限"}
        return ("include_only" if only else "include_add", None)
    return role


def _file_polarity_event(cue, before, after, *, has_next):
    if cue and cue.lastgroup == "negative":
        explicit = _TEXT_EXCLUDE.match(cue[0].strip())
        return "exclude", ("exclude", None) if explicit else None
    if (cue and _scoped_withdrawal(cue, after)) or (
        has_next and _REPLACED_MEMBER.fullmatch(after)
    ):
        group = _named_withdrawal(cue[0], after) if cue else None
        return "withdraw", ("withdraw", group) if group else None
    if _RESTATES.search(before) or _KEEP_TAIL.match(after):
        return "keep", None
    return None, None


def _scoped_withdrawal(cue, after):
    if _RESTRICTION.search(cue[0]) or _RESTRICTION_TAIL.match(after):
        return True
    if cue.lastgroup == "ambiguous":
        return False
    if cue.re is _TAIL:
        return bool(
            re.match(r"\s*(?:$|[,.;!?，。；！？)])", cue.string[cue.end() :])
        )
    if re.match(r"(?:instead|in place|no (?:longer|need))\b", cue[0], re.I):
        return True
    return bool(
        _COMMAND.search(cue.string, 0, cue.start())
        and (_DIRECT_END.match(after) or _LIST.fullmatch(after))
    )


def _suffix_exclusions(text, tokens):
    return {
        value
        for (start, end), active in _file_exclusion_evidence(
            text, "extensions"
        )
        if active
        for _, values in tokens
        for value in values
        if stated_extension(value, text[start:end])
    }


def _token_contexts(text, tokens):
    for index, ((start, end), _) in enumerate(tokens):
        previous = tokens[index - 1][0][1] if index else 0
        following = (
            tokens[index + 1][0][0] if index + 1 < len(tokens) else len(text)
        )
        yield index, text[previous:start], text[end:following]


def _token_cues(text, tokens):
    leading = None
    for index, before, after in _token_contexts(text, tokens):
        lead = _LEAD.search(before)
        if _negated_complement(before, after) or _concessive_inclusion(
            lead, after
        ):
            leading = None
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


def listed_with(query, members, field="formats"):
    """Return members written in one list with any of the given members."""
    text = file_evidence_text(query, field)
    runs, previous = [], None
    for (start, end), values in sorted(_tokens(text, field)):
        if previous is None or not _LIST.fullmatch(text[previous:start]):
            runs.append(set())
        runs[-1].update(values)
        previous = end
    return {value for run in runs if run & set(members) for value in run}


_SUFFIX_PREFERENCE = re.compile(
    r"(?:\bprefer(?:ably)?|[優优]先|最好(?:有|是)?)\s*$", re.I
)


def optional_members(query, field, *, final_edits=False):
    """Read optional or preferred operands without making them requirements."""
    text = file_evidence_text(query, field)
    members = {
        value
        for (start, _), values in _tokens(text, field)
        if _OPTIONAL.search(text, 0, start)
        or field == "extensions"
        and _SUFFIX_PREFERENCE.search(text, 0, start)
        for value in values
    }
    if final_edits and members:
        members.difference_update(grounded_file_roles(query, field))
    return members


def _negated_complement(before, after):
    lead = _LEAD.search(before)
    if not (outside := _OUTSIDE.match(after)):
        if not (lead and _EXCEPTION.fullmatch(lead[0].strip())):
            return False
        scope = list(split_clauses(before[: lead.start()]))[-1]
        tail = _TAIL.match(after)
        return bool(
            scope.strip()
            and (
                _NEGATION.search(scope)
                or (tail and tail.lastgroup == "negative")
            )
        )
    # In "除了 X 以外的格式都不需要", X is outside the negated scope.
    scope = next(split_clauses(after[outside.end() :].lstrip(" ,，")))
    return bool(
        _NEGATION.search(scope)
        or lead
        and lead.lastgroup == "negative"
        and not _EXCEPTION.fullmatch(lead[0].strip())
    )


def formats_excepted_from_negation(query):
    text = file_evidence_text(query, "formats")
    tokens = sorted(_tokens(text, "formats"))
    return {
        value
        for index, before, after in _token_contexts(text, tokens)
        if _negated_complement(before, after)
        for value in tokens[index][1]
    }


def unnamed_file_negation(clause):
    text = file_evidence_text(clause, "formats")
    return bool(_NEGATION.search(text)) and not (
        FORMAT_WORD.search(text) or names_extension(clause)
    )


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
_FILTER_LEAD = re.compile(r"(?:\b(?:only|in|as|use|using)|[用只])\s*$", re.I)
# Nouns about a format itself: "NetCDF tools", "CSV parsing errors".
_SUBJECT_HEAD = re.compile(
    r"\s*(?:(?:tool(?:s|ing)?|librar(?:y|ies)|pars(?:ers?|ing)|readers?|"
    r"writers?|convert(?:ers?|ing)|conversion|transformation|validat(?:ors?|ion)|"
    r"specifications?|specs?|standards?|schemas?|errors?|bugs?|software|"
    r"plugins?|packages?|compatibility|accessibility|tutorials?)\b|工具|"
    r"驗證|验证|[讀读]取|相容性|兼容性|[剖解]析|[轉转](?:換|换|譯|译)|"
    r"規[格範]|规[格范]|[標标]準|[標标]准|"
    r"[錯错][誤误]|函式庫|套件|程式|無障礙|无障碍|格式[轉转]譯|格式[轉转]译|[軟软]體|[軟软]件|教[學学程]|notebooks?\b)",
    re.I,
)


_CONVERTER = re.compile(
    rf"\bconvert(?:ers?|ing|s)?\s+(?:from\s+)?$"
    rf"|\bconvert(?:ers?|ing|s)?\s+(?:from\s+)?"
    rf"{FORMAT_WORD.pattern}\s+(?:in)?to\s+$",
    re.I,
)


def format_subjects(text):
    """Return names used as subjects without a separate filter occurrence."""
    subjects, filters = set(), set()
    for clause in list(split_clauses(text))[::2]:
        for (start, end), words in _tokens(clause, "formats"):
            head = _SUBJECT_HEAD.match(clause, end) or (
                "IPYNB" in words
                and re.match(r"\s+about\b", clause[end:], re.I)
            )
            if _CONVERTER.search(clause, 0, start) or (
                head
                and not _FILTER_CUE.search(clause, 0, start)
                and not _FILTER_LEAD.search(clause, 0, start)
            ):
                subjects.update(words)
            else:
                filters.update(words)
    return subjects - filters


def without_format_subjects(query):
    if not (names := format_subjects(query)):
        return query
    return FORMAT_WORD.sub(
        lambda match: (
            " " * len(match[0])
            if names.issuperset(format_word_values(match[0]))
            else match[0]
        ),
        query,
    )


def negative_suffix_formats(query):
    values, _ = file_polarities(query, "extensions")
    return {
        name
        for value in values
        if (name := canonical_format(value)) and name in FORMATS
    }


def grounded_names(request, sources, quote, field):
    current = getattr(request.state, field)
    names = stated_formats if field == "formats" else suffix_names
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
    included = set().union(*map(names, inclusion_sources))
    excluded = set().union(*map(names, sources))
    if field == "formats":
        _, superseded = format_evidence(sources[0])
        included -= superseded | format_subjects(sources[0])
        excluded -= format_subjects(sources[0])
    return (
        included | set(getattr(current, "include", ())),
        excluded | set(getattr(current, "exclude", ())),
    )


def suffix_names(query):
    text = file_evidence_text(query, "extensions")
    return {value for _, values in _suffix_tokens(text) for value in values}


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


_SUFFIX_ALL = re.compile(
    r"^(?:only\s+)?(?:with\s+)?both\s+|^(?:同[時时]|必須|必须)(?:有|包含)?\s*|"
    r"\s*(?:都[要需](?:有)?|全部都要|are all required)$",
    re.I,
)
_SUFFIX_EDIT = re.compile(
    r"^(?:(?P<add>add\b|(?:再)?加[上入]|增列)"
    r"|(?P<replace>only exclude|只排除|排除(?:清單|清单)?改[成為为]"
    r"|replace (?:the )?(?:excluded|blocked) (?:extensions?|suffixes) with)"
    rf"|(?P<withdraw>(?:{_WITHDRAW_VERBS}) (?:the )?exclusion"
    rf"(?: of| on| for)?\b|(?:{_WITHDRAW_CHINESE})\s*排除))\s*",
    re.I,
)


_SUFFIX_MEMBER = re.compile(
    r"把?\s*(?P<zh>\.[a-z0-9]+)\s*(?:從|从)(?:接受的|允許的|包含的)"
    r"副[檔档]名(?:中)?(?:移除|拿掉)"
    r"|(?:remove|drop)\s+(?P<en>\.[a-z0-9]+)\s+from\s+"
    r"(?:the\s+)?(?:accepted|allowed|included)\s+(?:suffixes|extensions)",
    re.I,
)
_SUFFIX_ADD_OPTION = re.compile(
    r"副[檔档]名(?:可|可以)?(?:再)?(?:加|加入)\s*(\.[a-z0-9]+)"
    r"(?:\s*作為選項)?",
    re.I,
)
_SUFFIX_NOUN = re.compile(
    r"\s+(?:file\s+)?(?:suffix|extension)$|(?:的)?副[檔档]名$", re.I
)


_SUFFIX_REMOVE = re.compile(
    rf"(?:\b(?:remove|drop)\b|{_WITHDRAW_CHINESE})\s*", re.I
)


def _standalone_suffix_removal(clause):
    match = _SUFFIX_REMOVE.match(clause)
    return extension_filter_operand(clause[match.end() :]) if match else None


def suffix_operation(clause, *, checked=True):
    clause = unicodedata.normalize("NFKC", clause).strip().rstrip(" .!?。")
    clause = re.sub(
        r"^file\s+(?=extensions?\b|suffix(?:es)?\b)", "", clause, flags=re.I
    )
    if checked and (member := _SUFFIX_MEMBER.fullmatch(clause)):
        return "remove", "any", ([member["zh"] or member["en"]], False)
    if checked and (removed := _standalone_suffix_removal(clause)):
        return "remove", "any", removed
    if checked and (addition := _SUFFIX_ADD_OPTION.fullmatch(clause)):
        return "add", "any", ([addition[1]], False)
    if match := _SUFFIX_EDIT.match(clause):
        payload = clause[match.end() :]
        if checked and match.lastgroup == "withdraw":
            payload = _SUFFIX_NOUN.sub("", payload)
            payload = re.sub(
                r"^(?:the\s+)?(?:files ending in\s+)?", "", payload, flags=re.I
            )
        return match.lastgroup, "any", extension_filter_operand(payload)
    stripped, count = _SUFFIX_ALL.subn("", clause)
    operand = extension_filter_operand(stripped)
    conjunctive = operand and re.search(r"\band\b|和|與|与|及", clause)
    return "set", "all" if count or conjunctive else "any", operand
