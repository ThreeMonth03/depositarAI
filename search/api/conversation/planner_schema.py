"""Build the constrained JSON Schema for model planning."""

import copy

from .calendar_eras import fiscal_year_offset
from .check.file_polarity import grounded_file_roles
from .decisions import STATE_FIELD_IDS, decision_schema_definitions
from .mention_slots import numbered_mentions
from .planner_models import CatalogTurnPlan, ModelTurnPlan


def model_plan_schema(
    *,
    allow_refine=True,
    relative_only=False,
    relative_texts=(),
    period_positions=(),
    state_fields=None,
    ranks=(),
    search_repair=False,
):
    """Constrain action/reason pairs in generation, not just after generation.

    Ollama's JSON grammar supports anyOf. Separate branches also prevent a
    clarification/rejection from carrying partially executable filters.
    Python validation remains the final authority for dates and state changes.
    """
    base = ModelTurnPlan.model_json_schema()
    definitions = base.pop("$defs", {})
    if state_fields is None:
        state_fields = {
            field for ids in STATE_FIELD_IDS.values() for field in ids
        }
    definitions.update(decision_schema_definitions(definitions, state_fields))
    # Match runtime mode/value constraints in generation too, so arithmetic
    # intent mistakes become grounded clarifications, not malformed-plan 503s.
    relative = definitions["RelativeTime"]
    if relative_texts:
        # Choose an exact detected span, not a free-form quotation that can
        # accidentally swallow a suffix (e.g. 最近一年 + 的). The engine still
        # verifies its meaning and rejects incomplete/compound constraints.
        relative["properties"]["text"] = {
            "type": "string",
            "enum": list(relative_texts),
        }
    alternatives = []
    for mode, low, high in (
        ("rolling", 1, 1000),
        ("calendar", -1000, 0),
        ("to_date", 0, 0),
    ):
        variant = copy.deepcopy(relative)
        variant["properties"]["mode"] = {"type": "string", "enum": [mode]}
        variant["properties"]["value"] = {
            "type": "integer",
            "minimum": low,
            "maximum": high,
        }
        alternatives.append(variant)
    next_fiscal_year = [
        text for text in relative_texts if fiscal_year_offset(text) == 1
    ]
    if next_fiscal_year:
        variant = copy.deepcopy(relative)
        variant["properties"].update(
            mode={"type": "string", "enum": ["calendar"]},
            unit={"type": "string", "enum": ["year"]},
            value={"type": "integer", "minimum": 1, "maximum": 1},
            text={"type": "string", "enum": next_fiscal_year},
        )
        alternatives.append(variant)
    definitions["RelativeTime"] = {"anyOf": alternatives}
    if period_positions:
        definitions["PeriodSide"]["properties"]["position"] = {
            "type": "integer",
            "enum": list(period_positions),
        }
    branches = []
    for action, reasons in {
        "new_search": ["none"],
        "refine": ["none"],
        "clarify": [
            "ambiguous_time",
            "missing_topic",
        ],
        "reject": ["off_topic", "unsafe"],
    }.items():
        if action == "refine" and not allow_refine:
            continue
        branch = _plan_branch(base, action, reasons, relative_only)
        if action in {"new_search", "refine"}:
            _decision_branch(branch, action, period_positions)
        branches.append(branch)
    unsupported = _plan_branch(
        base,
        "clarify",
        ["unsupported_condition", "location_not_supported"],
        relative_only,
    )
    del unsupported["properties"]["clarification"]
    branches.insert(-1, unsupported)
    if ranks:
        branches.extend(_catalog_plan_branches(ranks))
    return _plan_schema(definitions, branches, search_repair)


def slotted_plan_schema(mentions, *, query="", pending=False, **options):
    schema = model_plan_schema(**options)
    if not mentions:
        return schema
    schema["$defs"]["MentionRoles"] = _mention_schema(mentions, query, pending)
    for branch in schema["anyOf"]:
        _slot_condition_fields(branch, mentions, options.get("relative_only"))
        branch["properties"]["mention_roles"] = {
            "$ref": "#/$defs/MentionRoles"
        }
        branch["required"].append("mention_roles")
    return schema


def _slot_condition_fields(branch, mentions, relative_only):
    fields = branch["properties"]
    if fields["action"]["enum"][0] not in {"new_search", "refine"}:
        return
    slotted = {mention.field for mention in mentions}
    for field in slotted & {"formats", "extensions"}:
        fields[field] = {"type": "string", "enum": ["keep"]}
    if "time" in slotted and not relative_only:
        fields["time"] = {
            "anyOf": [
                {"type": "string", "enum": ["keep", "clear"]},
                {"$ref": "#/$defs/RelativeTime"},
                {"$ref": "#/$defs/LunarTime"},
            ]
        }


def _mention_schema(mentions, query, pending):
    slots = numbered_mentions(mentions)
    files = {
        field: grounded_file_roles(query, field, pending=pending)
        for field in {mention.field for mention in mentions} - {"time"}
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(slots),
        "properties": {
            key: {
                "type": "object",
                "additionalProperties": False,
                "required": ["role"],
                "properties": {
                    "role": {
                        "type": "string",
                        "enum": _mention_role_enum(mention, files),
                    }
                },
            }
            for key, mention in slots.items()
        },
    }


def _mention_role_enum(mention, files):
    roles = {
        files.get(mention.field, {}).get(value, (None, None))[0]
        for value in mention.values
    }
    if roles == {"include_add"}:
        return ["include_add", "include_only"]
    if len(roles) == 1 and None not in roles:
        return list(roles)
    return list(mention.roles)


def _plan_schema(definitions, branches, search_repair):
    if search_repair:
        branches = [
            branch
            for branch in branches
            if branch["properties"]["action"]["enum"] != ["clarify"]
        ]
        for branch in branches:
            fields = branch["properties"]
            if fields["action"]["enum"][0] in {"new_search", "refine"}:
                text_schema = next(
                    rule
                    for rule in fields["topic"]["anyOf"]
                    if rule["type"] == "string"
                )
                fields["topic"] = {**text_schema, "minLength": 1}
    return {"$defs": definitions, "anyOf": branches}


def _catalog_plan_branches(ranks):
    schema = CatalogTurnPlan.model_json_schema()
    for action in schema["properties"]["action"]["enum"]:
        branch = copy.deepcopy(schema)
        fields = branch["properties"]
        fields["action"] = {"type": "string", "enum": [action]}
        fields["record_rank"] = {
            "anyOf": [
                {"type": "integer", "enum": list(ranks)},
                {"type": "null"},
            ]
        }
        yield branch


def _decision_branch(branch, action, period_positions):
    fields = branch["properties"]
    decisions = (
        "NewSearchConditionDecisions"
        if action == "new_search"
        else "ConditionDecisions"
    )
    fields["decisions"] = {"$ref": f"#/$defs/{decisions}"}
    branch["required"].append("decisions")
    if not period_positions:
        del fields["period_selection"]


def _plan_branch(base, action, reasons, relative_only):
    branch = copy.deepcopy(base)
    fields = branch["properties"]
    fields["action"].update(type="string", enum=[action])
    fields["reason"] = {"type": "string", "enum": reasons}
    if action != "clarify":
        del fields["clarification"]
    if relative_only and action in {"new_search", "refine"}:
        fields["time"] = {
            "anyOf": [
                {"$ref": "#/$defs/RelativeTime"},
                {"type": "string", "enum": ["clear"]},
            ]
        }
    # Required in generation, so a model cannot drop a change by
    # omitting the field; recorded plans without it still read as keep.
    branch["required"] = sorted({*branch["required"], "extensions"})
    if action in {"clarify", "reject"}:
        del fields["decisions"]
        del fields["period_selection"]
        del fields["time_clear_text"]
        del fields["resource_target"]
        fields["topic"] = {"type": "null"}
        for key in ("time", "formats", "extensions"):
            fields[key] = {"type": "string", "enum": ["keep"]}
    return branch
