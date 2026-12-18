"""Define and apply typed file condition edits."""

from typing import Annotated, Literal, TypeVar, overload

from pydantic import Field, field_validator

from search.catalog.formats import MAX_EXTENSION_CHARS, literal_extension
from search.planning.conditions import FormatName

from ..retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from ..shared.schemas import StrictModel

MAX_FORMAT_VALUES = 4


FormatValues = Annotated[
    list[FormatName],
    Field(
        min_length=1,
        max_length=MAX_FORMAT_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
]


def _unique(values):
    if len(values) != len(set(values)):
        raise ValueError("duplicate condition values")
    return values


class IncludeEdit(StrictModel):
    """Replace the required-format group: any one, or every listed format."""

    mode: Literal["any", "all"]
    values: FormatValues

    @field_validator("values")
    @classmethod
    def unique_values(cls, value):
        return _unique(value)


class FormatEdit(StrictModel):
    """Edit each format group: keep it, clear it, or replace it whole."""

    include: Literal["keep", "clear"] | IncludeEdit
    exclude: Literal["keep", "clear"] | FormatValues

    @field_validator("exclude")
    @classmethod
    def unique_exclusions(cls, value):
        return value if isinstance(value, str) else _unique(value)


ConditionIncludeEdit = IncludeEdit


ConditionFormatEdit = FormatEdit


# A model may write ".CSV" or "csv"; the edit stores the canonical form.
ExtensionText = Annotated[
    str,
    Field(
        max_length=MAX_EXTENSION_CHARS + 1,
        pattern=r"^\.?[A-Za-z0-9]{1,16}(?:\.[A-Za-z0-9]{1,16}){0,2}$",
    ),
]
MAX_EXTENSION_VALUES = 4
ExtensionValues = Annotated[
    list[ExtensionText],
    Field(
        min_length=1,
        max_length=MAX_EXTENSION_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
]


def _canonical_extensions(values):
    # ".CSV" and "csv" are one literal value; keep it once, in order.
    return list(dict.fromkeys(literal_extension(value) for value in values))


class ExtensionInclude(StrictModel):
    """Replace the required-extension group: any one, or every value."""

    mode: Literal["any", "all"]
    values: ExtensionValues

    @field_validator("values")
    @classmethod
    def canonical_values(cls, value):
        return _canonical_extensions(value)


class ExtensionEdit(StrictModel):
    """Edit each literal-extension group: keep, clear or replace it whole."""

    include: Literal["keep", "clear"] | ExtensionInclude
    exclude: Literal["keep", "clear"] | ExtensionValues

    @field_validator("exclude")
    @classmethod
    def canonical_exclusions(cls, value):
        return (
            value if isinstance(value, str) else _canonical_extensions(value)
        )

    def values(self):
        """Every extension this edit writes into the state."""
        include = [] if isinstance(self.include, str) else self.include.values
        exclude = [] if isinstance(self.exclude, str) else self.exclude
        return [*include, *exclude]


class FormatConflict(ValueError):
    """One value would be both required and excluded."""


_Group = TypeVar(
    "_Group", bound=FormatCondition | ExtensionCondition | CatalogCondition
)


@overload
def apply_format_edit(
    current: FormatCondition | None, edit
) -> FormatCondition | None: ...


@overload
def apply_format_edit(
    current: _Group | None, edit, condition: type[_Group]
) -> _Group | None: ...


def apply_format_edit(
    current: FormatCondition | ExtensionCondition | CatalogCondition | None,
    edit,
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
