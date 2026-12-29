"""Check the bounds and types of a reranker request."""

import pytest

from depositarai.reranker import contract


class ContractTests:
    __test__ = True

    @pytest.mark.parametrize(
        ("query", "passages"),
        [
            pytest.param("", ["a"], id="empty-query"),
            pytest.param("a", [], id="no-passages"),
            pytest.param("a", ["a"] * 21, id="too-many-passages"),
            pytest.param("a", ["a" * 8193], id="long-passage"),
            pytest.param("a", ["\ud800"], id="unpaired-surrogate"),
            pytest.param("a" * 513, ["a"], id="long-query"),
            pytest.param(True, ["a"], id="boolean-query"),
        ],
    )
    def test_request_bounds(self, query, passages):
        with pytest.raises((ValueError, UnicodeError)):
            contract.validate_request({"query": query, "passages": passages})
