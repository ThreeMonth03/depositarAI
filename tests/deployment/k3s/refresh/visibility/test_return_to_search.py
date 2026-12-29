"""A withdrawn dataset comes back only if search can't show an older text.

The source says that the dataset is public again. The hourly check then takes
it off the list only in a state where all of this is true:

- the check has withdrawn it, not a person,
- no change of the catalog is unfinished,
- the catalog in use was read after the source last hid the dataset, and
- so was the other catalog, unless it has the same text or no text of it.

In every other state the dataset stays hidden. Then the report counts it as
waiting for a refresh, except after the decision of a person.
"""

import json
from itertools import product
from typing import NamedTuple
from unittest.mock import patch

from depositarai import eligibility
from depositarai.operations import withdrawals
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import visibility

from .stand_in_list import IDS, VisibilityFixture

DATASET = IDS[0]
CURRENT = watchdog.Dataset("water", "new text", "new page")
HIDDEN, HIDDEN_AGAIN, NOW = 100, 200, 400
# Never, before, at and after both times, and a time that has yet to come.
READ_AT = (None, 99, HIDDEN, 150, HIDDEN_AGAIN, 201, 300, 401)
UNREADABLE = "can't be read"
HARMLESS = {"no text": {}, "same text": {DATASET: CURRENT}}
OTHER_CATALOG = HARMLESS | {
    "old text": {DATASET: CURRENT._replace(document="old text")},
    "old page": {DATASET: CURRENT._replace(presentation="old page")},
    UNREADABLE: None,
}


class State(NamedTuple):
    by_a_person: bool
    hidden_again: bool
    unfinished: bool
    other: str
    read_at: int | None
    other_read_at: int | None

    def comes_back(self):
        last = HIDDEN_AGAIN if self.hidden_again else HIDDEN
        newer = [
            time is not None and last < time <= NOW
            for time in (self.read_at, self.other_read_at)
        ]
        if self.by_a_person or self.unfinished:
            return False
        if self.other in HARMLESS:
            return newer[0]
        return self.other != UNREADABLE and all(newer)


def states():
    choice = (False, True)
    for values in product(
        choice, choice, choice, OTHER_CATALOG, READ_AT, READ_AT
    ):
        state = State(*values)
        # A check during a change stops if it can't read both catalogs.
        if not (state.unfinished and state.other == UNREADABLE):
            yield state


class ReturnTests(VisibilityFixture):
    def test_a_dataset_returns_only_if_no_catalog_has_an_older_text(self):
        def read(catalog):
            if catalog["datasets"] is None:
                raise ValueError(UNREADABLE)
            return catalog["datasets"]

        for module, name, stand_in in (
            (watchdog, "catalog_datasets", read),
            (withdrawals.time, "time", lambda: NOW),
            (visibility, "public_names", lambda _: {CURRENT.name}),
            (visibility, "dataset_state", lambda *_: visibility.PUBLIC),
        ):
            self.enterContext(patch.object(module, name, stand_in))
        route = self.enterContext(patch.object(watchdog, "routed_inputs"))
        for state in states():
            entry = {
                "evidence": "manual" if state.by_a_person else "private",
                "observed_at": withdrawals.observed_at(HIDDEN),
            }
            data = {
                eligibility.FILE_NAME: eligibility.encode(
                    1, {DATASET: entry}
                ).decode()
            }
            if state.hidden_again:
                data[watchdog.OBSERVED] = json.dumps(
                    {DATASET: withdrawals.observed_at(HIDDEN_AGAIN)}
                )
            self.configmap["data"] = data
            route.return_value = watchdog.RoutedInputs(
                {
                    "datasets": {DATASET: CURRENT},
                    "fetched_at": state.read_at,
                },
                "eligibility-fixture",
                {
                    "datasets": OTHER_CATALOG[state.other],
                    "fetched_at": state.other_read_at,
                },
                state.unfinished,
            )
            report = watchdog.run({"root": self.root}, watchdog.CHECK)
            back = state.comes_back()
            self.assertEqual(
                (back, not back and not state.by_a_person),
                (not self.listed(), report["waiting_for_refresh"] == 1),
                state,
            )
