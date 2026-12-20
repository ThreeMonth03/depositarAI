"""Decode bounded literal suffix edits for planner recovery."""

import re
import unicodedata
from dataclasses import dataclass

from pydantic import ValidationError

from ...retrieval.schemas import ExtensionCondition
from .. import extract
from ..file_edits import (
    ExtensionEdit,
    ExtensionInclude,
    FormatConflict,
    apply_format_edit,
    canonical_format_edit,
)
from ..file_grounding import (
    _group_commands,
    extension_filter_operand,
    names_extension,
)
from ..planner_models import TurnPlan

_SUFFIX_ALL = re.compile(
    r"^(?:with\s+)?both\s+|^(?:同[時时]|必須|必须)(?:有|包含)?\s*|"
    r"\s*(?:都[要需](?:有)?|全部都要|are all required)$",
    re.I,
)
_SUFFIX_EDIT = re.compile(
    r"^(?:(?P<add>add\b|(?:再)?加[上入]|增列)"
    r"|(?P<replace>only exclude|只排除|排除(?:清單|清单)?改[成為为]"
    r"|replace (?:the )?(?:excluded|blocked) (?:extensions?|suffixes) with)"
    r"|(?P<withdraw>(?:withdraw|remove|undo|lift) (?:the )?exclusion"
    r"(?: of| on| for)?\b|(?:取消|解除|移除)\s*排除))\s*",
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


def _suffix_operation(clause, *, checked=True):
    clause = unicodedata.normalize("NFKC", clause).strip().rstrip(" .!?。")
    if checked and (member := _SUFFIX_MEMBER.fullmatch(clause)):
        return "remove", "any", ([member["zh"] or member["en"]], False)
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
    return "set", "all" if count else "any", operand


def closed_suffix_edit(query):
    clauses = tuple(filter(None, extract.file_edit_clauses(query)))
    return bool(clauses) and all(
        _suffix_operation(c, checked=False)[2] for c in clauses
    )


def _suffix_patch(operation, mode, operand, current):
    values, negated = operand
    values = [value.removeprefix(".") for value in values]
    excluded = current.exclude if current else []
    if operation == "withdraw":
        remaining = [value for value in excluded if value not in values]
        return {"exclude": remaining or "clear"}
    if operation == "remove":
        return _suffix_withdrawal(current, values, mode)
    if negated or operation == "replace":
        if operation != "replace":
            values = [*excluded, *values]
        return {"exclude": list(dict.fromkeys(values))}
    if operation == "add" and current and current.include:
        values = [*current.include, *values]
        mode = current.mode
    return {"include": {"mode": mode, "values": list(dict.fromkeys(values))}}


def _suffix_withdrawal(current, values, mode):
    remaining = [
        value
        for value in getattr(current, "include", ())
        if value not in values
    ]
    include = {"mode": current.mode if current else mode, "values": remaining}
    return {"include": include if remaining else "clear"}


def _literal_suffix_patch(clause, state):
    operation, mode, operand = _suffix_operation(clause)
    commands = _group_commands((clause,), "extensions")
    patch = (
        _suffix_patch(operation, mode, operand, state.extensions)
        if operand
        else {}
    )
    return (
        ExtensionEdit(
            **{"include": "keep", "exclude": "keep", **commands, **patch}
        )
        if commands or patch
        else None
    )


@dataclass(frozen=True)
class ExtensionCheck:
    plan: TurnPlan
    unconfirmed: bool = False
    invalid_values: tuple[str, ...] = ()
    omitted_clauses: tuple[str, ...] = ()


def _planned_suffix_values(edit):
    excluded = edit.exclude if isinstance(edit.exclude, list) else ()
    included = edit.include
    return set(excluded) | (
        set(included.values)
        if isinstance(included, ExtensionInclude)
        else set()
    )


def _missing_suffix_operand(operation, clause):
    return [clause] if operation != "set" and names_extension(clause) else []


def literal_extension_edits(plan, state, clauses):
    current = state.extensions if plan.action == "refine" else None
    keep = {"include": "keep", "exclude": "keep"}
    edits, omitted = {}, []
    for clause in clauses:
        operation, mode, operand = _suffix_operation(clause)
        if not operand:
            omitted.extend(_missing_suffix_operand(operation, clause))
            continue
        if (
            operation == "set"
            and mode == "any"
            and not operand[1]
            and isinstance(plan.extensions, ExtensionEdit)
            and _planned_suffix_values(plan.extensions).intersection(
                value.removeprefix(".") for value in operand[0]
            )
        ):
            continue
        patch = _suffix_patch(operation, mode, operand, current)
        try:
            current = apply_format_edit(
                current, ExtensionEdit(**{**keep, **patch}), ExtensionCondition
            )
        except (FormatConflict, ValidationError):
            omitted.append(clause)
        else:
            edits.update(patch)
    if not (edits or omitted):
        return None
    if edits and not omitted and isinstance(plan.extensions, ExtensionEdit):
        keep = plan.extensions.model_dump()
    plan = plan.model_copy(
        update={
            "extensions": canonical_format_edit(
                ExtensionEdit(**{**keep, **edits})
            )
        }
    )
    return ExtensionCheck(plan, omitted_clauses=tuple(omitted))
