from unittest.mock import Mock

import pytest

from depositarai.catalog import geometry, geometry_limits, language, spatial
from depositarai.catalog.build import normalize


def test_projected_text_stops_at_aggregate_budget(monkeypatch):
    redact = Mock(wraps=normalize._redact_emails)
    monkeypatch.setattr(normalize, "_redact_emails", redact)
    monkeypatch.setattr(normalize, "_MAX_JOIN_CHARS", 22)

    def parts():
        yield "Monthly archive"
        yield "operator@depositarai.test"
        pytest.fail("the projection pulled text beyond its budget")

    counters = {}
    assert (
        normalize._bounded_join(parts(), "fess_content", counters, "clipped")
        == "Monthly archive...[truncated]"
    )
    assert redact.call_args.args[0] == "Monthly archive"
    assert counters == {"clipped": 1}


def test_normal_projection_preserves_token_boundaries_and_redaction():
    counters = {}
    output = normalize._bounded_join(
        ["  Monthly archive ", "\toperator@depositarai.test ", " CSV "],
        "fess_content",
        counters,
        "clipped",
    )
    assert output == "Monthly archive [email removed] CSV"
    assert counters == {"fess_email_addresses_redacted": 1}


def test_publisher_language_evidence_ignores_contact_and_link_text():
    text = "由地方機關提供測站觀測資料 https://www.depositarai.test/info"
    contact = "contact@depositarai.test"
    assert language.infer_language(text, contact, ()) == "zho"


def _polygons():
    return {
        "type": "MultiPolygon",
        "coordinates": [
            [[[0, 0], [1, 0], [0, 1], [0, 0]]],
            [[[2, 0], [3, 0], [2, 1], [2, 0]]],
        ],
    }


def test_publisher_position_budget_precedes_topology(monkeypatch):
    topology = Mock(wraps=geometry._self_intersects)
    monkeypatch.setattr(geometry, "_self_intersects", topology)
    monkeypatch.setattr(geometry_limits, "MAX_GEOMETRY_POSITIONS", 7)
    source = {
        "spatial": _polygons(),
        "x_min": 0,
        "y_min": 0,
        "x_max": 3,
        "y_max": 1,
    }

    extent, issues = spatial.catalog_extent(source, shape_codes=())

    assert extent["provenance"] == "bbox_derived"
    assert issues == ["invalid_geometry"]
    topology.assert_not_called()
