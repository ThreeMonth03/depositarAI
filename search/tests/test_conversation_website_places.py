"""Check committed place conditions through the browser's conversation app."""

import pytest

from tests.support import web_fixture
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import KEY

pytestmark = pytest.mark.image


@pytest.fixture
def website_turn(monkeypatch, tmp_path):
    key = tmp_path / "api-key"
    key.write_text(KEY + "\n", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setattr(web_fixture, "key", lambda: key)
    with ASGITestClient(web_fixture.conversation()) as client:

        def turn(query):
            response = client.post(
                "/v1/turn",
                headers={"Authorization": "Bearer " + KEY},
                json={"query": query},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["status"] == "ok", body
            assert body["search"]["cards"], body
            return body

        yield turn


@pytest.mark.parametrize(
    ("query", "area"),
    [
        ("找北部從 2020 到 2025 年的土壤樣本 CSV", "region:北部"),
        (
            "Find northern Taiwan soil samples for 2024, CSV only.",
            "region:北部",
        ),
        ("臺北市大安區的地圖土壤樣本", "county:63000030"),
    ],
)
def test_website_turn_applies_region_or_township(website_turn, query, area):
    reply = website_turn(query)
    assert reply["state"].get("place") == area
    assert reply["search"]["applied_conditions"]["place"] == area


def test_website_turn_reports_unapplied_distance_with_place(website_turn):
    reply = website_turn("找澎湖方圓六公里的古蹟資料")
    assert reply["state"]["place"] == f"prefer:{10016}"
    labels = [
        label
        for notice in reply["notice_details"]["notices"]
        if notice["code"] == "conditions_omitted"
        for label in notice["params"]["labels"]
    ]
    assert labels.count({"kind": "category", "value": "distance_filter"}) == 1
