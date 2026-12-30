"""Define and apply typed file condition edits."""

from typing import TYPE_CHECKING, Annotated, Literal, TypeVar, overload

from pydantic import AfterValidator, Field

# The turn wording still imports this name from the edit module.
from depositarai.api.conversation.turn.file_words import (
    REPLACEMENT as REPLACEMENT,
)
from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.formats import MAX_EXTENSION_CHARS, literal_extension
from depositarai.conditions.predicates import MAX_GROUP_VALUES
from depositarai.conditions.query import (
    FormatName,
)


def _unique(values: list[str]):
    if len(values) != len(set(values)):
        raise ValueError("duplicate condition values")
    return values


FormatValues = Annotated[
    list[FormatName],
    Field(
        min_length=1,
        max_length=MAX_GROUP_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
    AfterValidator(_unique),
]


class IncludeEdit(StrictModel):
    """Replace the required-format group: any one, or every listed format."""

    mode: Literal["any", "all"]
    values: FormatValues


class FormatEdit(StrictModel):
    """Edit each format group: keep it, clear it, or replace it whole."""

    include: Literal["keep", "clear"] | IncludeEdit
    exclude: Literal["keep", "clear"] | FormatValues


# A model may write ".CSV" or "csv"; the edit stores the canonical form.
ExtensionText = Annotated[
    str,
    Field(
        max_length=MAX_EXTENSION_CHARS + 1,
        pattern=r"^\.?[A-Za-z0-9]{1,16}(?:\.[A-Za-z0-9]{1,16}){0,2}$",
    ),
]


def _canonical_extensions(values: list[str]):
    # ".CSV" and "csv" are one literal value; keep it once, in order.
    return list(dict.fromkeys(literal_extension(value) for value in values))


ExtensionValues = Annotated[
    list[ExtensionText],
    Field(
        min_length=1,
        max_length=MAX_GROUP_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
    AfterValidator(_canonical_extensions),
]


class ExtensionInclude(StrictModel):
    """Replace the required-extension group: any one, or every value."""

    mode: Literal["any", "all"]
    values: ExtensionValues


class ExtensionEdit(StrictModel):
    """Edit each literal-extension group: keep, clear or replace it whole."""

    include: Literal["keep", "clear"] | ExtensionInclude
    exclude: Literal["keep", "clear"] | ExtensionValues


# Log events record this class name.
class FormatConflict(ValueError):  # noqa: N818
    """One value would be both required and excluded."""


if TYPE_CHECKING:
    from .catalog_edits import CatalogEdit

    _Edit = FormatEdit | ExtensionEdit | CatalogEdit | Literal["keep", "clear"]


_Group = TypeVar(
    "_Group", bound=FormatCondition | ExtensionCondition | CatalogCondition
)


@overload
def apply_format_edit(
    current: FormatCondition | None, edit: "_Edit"
) -> FormatCondition | None: ...


@overload
def apply_format_edit(
    current: _Group | None, edit: "_Edit", condition: type[_Group]
) -> _Group | None: ...


def apply_format_edit(
    current: FormatCondition | ExtensionCondition | CatalogCondition | None,
    edit: "_Edit",
    condition: type[
        FormatCondition | ExtensionCondition | CatalogCondition
    ] = FormatCondition,
) -> FormatCondition | ExtensionCondition | CatalogCondition | None:
    """Return the committed value group after one validated edit."""
    if edit == "keep":
        return current
    if edit == "clear":
        return None
    mode, include, exclude = (
        (current.mode, list(current.include), list(current.exclude))
        if current is not None
        else ("any", [], [])
    )
    if edit.include == "clear":
        mode, include = "any", []
    elif edit.include != "keep":
        mode, include = edit.include.mode, list(edit.include.values)
    if edit.exclude == "clear":
        exclude = []
    elif edit.exclude != "keep":
        exclude = list(edit.exclude)
    if not include and not exclude:
        return None
    if set(include) & set(exclude):
        raise FormatConflict("value included and excluded")
    return condition.model_validate(
        {"mode": mode, "include": include, "exclude": exclude}
    )


_FileEdit = TypeVar(
    "_FileEdit", bound=FormatEdit | ExtensionEdit | Literal["keep", "clear"]
)


def canonical_format_edit(
    value: _FileEdit,
) -> _FileEdit | Literal["keep", "clear"]:
    """Collapse an edit that keeps or clears both groups to one keyword."""
    if (
        isinstance(value, (FormatEdit, ExtensionEdit))
        and value.include == value.exclude
    ):
        if value.include == "keep":
            return "keep"
        if value.include == "clear":
            return "clear"
    return value
