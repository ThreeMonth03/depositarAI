"""A month without a year takes it from the period of the search."""

import pytest

from depositarai.api.conversation.message import ReadMessage
from depositarai.api.conversation.wire.types import TurnRequest
from tests.api.conversation.fixtures.mentions import CLOCK


@pytest.mark.parametrize(
    ("start", "end", "query", "periods"),
    [
        ("2021-12", "2022-02", "Just January", ["2022-01/2022-01"]),
        ("2021-12", "2022-02", "改成二月", ["2022-02/2022-02"]),
        ("2021-12", "2022-02", "其中12月的有幾筆？", ["2021-12/2021-12"]),
        ("2021-12-15", "2022-02-10", "12月", ["2021-12/2021-12"]),
        ("2021-12", "2022-02", "since January", ["2022-01/2022-01"]),
        # The period has no April. A list, a range and a day are more than a
        # month.
        ("2021-12", "2022-02", "只看4月", []),
        ("2021-12", "2022-02", "1月和2月", []),
        ("2021-12", "2022-02", "1月到4月", []),
        ("2021-12", "2022-02", "January through spring", []),
        ("2021-12", "2022-02", "January 15", []),
        ("2021-12", "2022-02", "一月十日", []),
        ("2021-12", "2022-02", "only 2020 January", ["2020/2020"]),
        # A longer period can have a month twice.
        ("2021-06", "2022-08", "October", ["2021-10/2021-10"]),
        ("2021-06", "2022-08", "July", []),
        ("2021", "2022", "July", []),
        ("2020-12", "2022-02", "January", []),
    ],
)
def test_a_month_of_a_period_across_new_year(start, end, query, periods):
    request = TurnRequest(
        query=query,
        state={"topic": "snow", "time": {"start": start, "end": end}},
        context=CLOCK,
    )
    message = ReadMessage.read_conditions(
        request, supports_place=True, empty_choices=(), publisher_names=None
    )
    values = [item.values for item in message.condition_mentions]
    assert ["/".join(value) for value in values if value] == periods
