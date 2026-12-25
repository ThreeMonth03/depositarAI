"""Fill what a publisher left out of a record.

The build runs all STEPS in their order. The check of a finished catalog runs
them again and compares the values, and the search can read each of them. So a
new step is one class in this file. It needs a new RECIPE_VERSION too.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from . import language, policy, regions, spatial


@dataclass(frozen=True)
class Record:
    """What a step can read. The cleaning has already gone over all texts."""

    # The record as the catalog stores it.
    catalog: dict[str, Any]
    # What the publisher says about single files. The catalog doesn't store it.
    remarks: tuple[str, ...]


class Step(ABC):
    """Find one thing that the publisher left out."""

    # The step writes its value into this field of the record.
    field: str
    # The first RECIPE_VERSION with this step. After a release, the search
    # still reads the catalog from before, which can't have the field yet.
    since: int

    @abstractmethod
    def given(self, catalog: dict[str, Any]) -> bool:
        """Tell if the publisher has filled this in. Then the step stops."""

    @abstractmethod
    def find(self, record: Record) -> Any:
        """Return the value, or nothing if the texts leave a doubt."""

    def add(self, record: Record) -> None:
        if not self.given(record.catalog) and (value := self.find(record)):
            record.catalog[self.field] = value


class Places(Step):
    """The towns that the title or the description names."""

    field = "inferred_regions"
    since = 1

    def given(self, catalog):
        # The search also reads the names, next to a shape of the publisher.
        return False

    def find(self, record):
        return regions.infer_regions(
            record.catalog["title"], record.catalog["notes"]
        )

    def add(self, record):
        super().add(record)
        catalog = record.catalog
        if catalog["extent"] == spatial.UNKNOWN:
            catalog["extent"] = spatial.places_extent(
                catalog["spatial_issues"], catalog.get(self.field, ())
            )


class Language(Step):
    field = "inferred_language"
    since = 1

    def given(self, catalog):
        return bool(catalog["language"])

    def find(self, record):
        catalog = record.catalog
        files = (
            resource[field]
            for resource in catalog["resources"]
            for field in ("name", "description")
        )
        return language.infer_language(
            catalog["title"],
            catalog["notes"],
            (catalog["remarks"], *files, *record.remarks),
        )


class County(Step):
    """The county, for a record without any more precise place."""

    field = "inferred_county"
    since = 1

    def given(self, catalog):
        return catalog["extent"]["provenance"] != "unknown"

    def find(self, record):
        catalog = record.catalog
        return regions.infer_county(
            catalog["title"],
            catalog["notes"],
            catalog["tags"] + catalog["keywords"],
        )


class Period(Step):
    field = "derived_coverage"
    since = 1

    def given(self, catalog):
        return catalog["temporal"]["status"] != "absent"

    def find(self, record):
        return policy.derived_coverage(record.catalog)


STEPS: tuple[Step, ...] = (Places(), Language(), County(), Period())
