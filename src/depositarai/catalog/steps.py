"""Fill what a publisher left out of a record.

The build runs all STEPS in their order. The check of a finished catalog runs
them again and compares the values, and the search can read each of them. So a
new step is one class in this file. It needs a new RECIPE_VERSION too.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import chain
from typing import Any

from . import coordinates, language, regions, spatial
from .formats import file_urls

MAX_POINTS = 20


@dataclass(frozen=True)
class Record:
    """What a step can read. The cleaning has already gone over all texts."""

    # The record as the catalog stores it.
    catalog: dict[str, Any]
    # What the publisher says about single files. The catalog doesn't store it.
    remarks: tuple[str, ...] = ()
    # The texts of its CSV and PDF files, as far as the site has read them.
    files: tuple[str, ...] = ()
    # Alternate links are only in the source, outside the cleaned record.
    has_alternate_link: bool = False
    recipe_version: int | None = None
    # Why a step left out what it had found. The manifest counts them.
    refused: set[str] = field(default_factory=set)

    def follows(self, version: int):
        """Tell if the rules of this RECIPE_VERSION apply to the record."""
        return self.recipe_version is None or self.recipe_version >= version


class Step(ABC):
    """Find one thing that the publisher left out."""

    # The step writes its value into this field of the record.
    field: str
    # The first RECIPE_VERSION with this step. After a release, the search
    # still reads the catalog from before, which can't have the field yet.
    since: int
    # The reasons that the step can give to refuse().
    reasons: tuple[str, ...] = ()

    @abstractmethod
    def given(self, catalog: dict[str, Any]) -> bool:
        """Tell if the publisher has filled this in. Then the step stops."""

    @abstractmethod
    def find(self, record: Record) -> Any:
        """Return the value, or nothing if the texts leave a doubt."""

    def add(self, record: Record) -> None:
        if not self.given(record.catalog) and (value := self.find(record)):
            record.catalog[self.field] = value

    def refuse(self, record: Record, reason: str) -> None:
        record.refused.add(f"refused_{self.field}_{reason}")


class Places(Step):
    """The towns that the title or the description names."""

    field = "inferred_regions"
    since = 1

    def given(self, catalog: dict[str, Any]):
        # The search also reads the names, next to a shape of the publisher.
        return False

    def find(self, record: Record):
        return regions.infer_regions(
            record.catalog["title"],
            record.catalog["notes"],
            doubt_landmarks=record.follows(7),
        )

    def add(self, record: Record):
        super().add(record)
        catalog = record.catalog
        if catalog["extent"] == spatial.UNKNOWN:
            catalog["extent"] = spatial.places_extent(
                catalog["spatial_issues"], catalog.get(self.field, ())
            )


class Language(Step):
    field = "inferred_language"
    since = 1

    def given(self, catalog: dict[str, Any]):
        return bool(catalog["language"])

    def find(self, record: Record):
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

    def given(self, catalog: dict[str, Any]):
        return catalog["extent"]["provenance"] != "unknown"

    def find(self, record: Record):
        catalog = record.catalog
        return regions.infer_county(
            catalog["title"],
            catalog["notes"],
            catalog["tags"] + catalog["keywords"],
        )


class Coordinates(Step):
    """The points in the files, if they agree with what the record names."""

    field = "extent"
    since = 3
    reasons = ("old_system", "elsewhere", "too_many", "other_town")

    def given(self, catalog: dict[str, Any]):
        # A shape that can't be read still tells that the publisher knew one.
        return (
            "shape" in catalog["extent"]
            or "invalid_geometry" in catalog["spatial_issues"]
        )

    def find(self, record: Record):
        catalog = record.catalog
        named = spatial.region_codes(catalog.get("inferred_regions", ()))
        counties = {code[:5] for code in named}
        if county := catalog.get("inferred_county"):
            counties.add(county)
        found = {}
        for text in record.files:
            if coordinates.in_old_system(text):
                self.refuse(record, "old_system")
                continue
            for meanings in coordinates.points(text):
                towns = {
                    point: codes
                    for point in meanings
                    if (codes := spatial.point_townships(point, counties))
                }
                if len(towns) != 1:
                    self.refuse(record, "elsewhere")
                    continue
                found |= towns
                if len(found) > MAX_POINTS:
                    self.refuse(record, "too_many")
                    return None
        if not found:
            return None
        towns = chain.from_iterable(found.values())
        if named and record.follows(7) and set(named).isdisjoint(towns):
            # The text names one town and the files another. All that is sure
            # is the county, because no point outside it has counted.
            self.refuse(record, "other_town")
            catalog[County.field] = named[0][:5]
            return spatial.UNKNOWN
        return spatial.points_extent(found, named)


# The publisher explicitly invites readers to ask for the files.
_NOT_PUBLIC = "未公開,意者請洽"


class FileAccess(Step):
    """How a visitor gets the files. CKAN has no field for it."""

    field = "inferred_file_access"
    since = 4

    def given(self, catalog: dict[str, Any]):
        return False

    def find(self, record: Record):
        files = record.catalog["resources"]
        if record.has_alternate_link or any(
            file_urls(file, recipe_version=record.recipe_version)
            for file in files
        ):
            return "available"
        if files and all(
            file["description"].startswith(_NOT_PUBLIC) for file in files
        ):
            return "on_request"
        return "none"


STEPS: tuple[Step, ...] = (
    Places(),
    Language(),
    County(),
    Coordinates(),
    FileAccess(),
)


def version_shown(record: Mapping[str, Any]):
    """Tell which steps have run, for a catalog that names no version.

    The extent says nothing, because it is older than the steps.
    """
    return max(
        (
            step.since
            for step in STEPS
            if step.field in record and step.field != "extent"
        ),
        default=1,
    )


def reasons():
    """Name the counters of what the steps left out."""
    return {
        f"refused_{step.field}_{reason}"
        for step in STEPS
        for reason in step.reasons
    }
