"""Represent exact catalog condition edits shared by turns and plans."""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from depositarai.catalog.policy import catalog_label
from depositarai.planning.predicates import MAX_CATALOG_VALUES

from ..retrieval.schemas import CatalogLabel
from ..shared.schemas import StrictModel
from .file_edits import _unique

CatalogValues = Annotated[
    list[CatalogLabel], Field(min_length=1, max_length=MAX_CATALOG_VALUES)
]


def _catalog_values(values):
    if not all(catalog_label(value) for value in values):
        raise ValueError("invalid catalog label")
    return _unique(values)


class CatalogInclude(StrictModel):
    mode: Literal["any"]
    values: CatalogValues

    @field_validator("values")
    @classmethod
    def checked_values(cls, value):
        return _catalog_values(value)


class CatalogEdit(StrictModel):
    """Keep, clear, or replace each side of an exact catalog condition."""

    include: Literal["keep", "clear"] | CatalogInclude
    exclude: Literal["keep", "clear"] | CatalogValues

    @field_validator("exclude")
    @classmethod
    def checked_values(cls, value):
        return value if isinstance(value, str) else _catalog_values(value)
