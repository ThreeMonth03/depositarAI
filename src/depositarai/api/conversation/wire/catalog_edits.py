"""Represent exact catalog condition edits shared by turns and plans."""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field

from depositarai.api.retrieval.schemas import (
    CatalogCondition,
    CatalogLabel,
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.policy import catalog_label
from depositarai.conditions.predicates import MAX_CATALOG_VALUES

from .file_edits import (
    ExtensionEdit,
    ExtensionInclude,
    FormatEdit,
    IncludeEdit,
    _unique,
)


def _catalog_values(values: list[CatalogLabel]):
    if not all(catalog_label(value) for value in values):
        raise ValueError("invalid catalog label")
    return _unique(values)


CatalogValues = Annotated[
    list[CatalogLabel],
    Field(min_length=1, max_length=MAX_CATALOG_VALUES),
    AfterValidator(_catalog_values),
]


class CatalogInclude(StrictModel):
    mode: Literal["any"]
    values: CatalogValues


class CatalogEdit(StrictModel):
    """Keep, clear, or replace each side of an exact catalog condition."""

    include: Literal["keep", "clear"] | CatalogInclude
    exclude: Literal["keep", "clear"] | CatalogValues


Group = FormatCondition | ExtensionCondition | CatalogCondition
GroupEdit = FormatEdit | ExtensionEdit | CatalogEdit
GroupInclude = IncludeEdit | ExtensionInclude | CatalogInclude

# The conditions that hold several values, with the parts of their edits.
GROUP_EDITS = {
    "formats": (FormatEdit, IncludeEdit),
    "extensions": (ExtensionEdit, ExtensionInclude),
    **dict.fromkeys(CATALOG_FIELDS, (CatalogEdit, CatalogInclude)),
}
