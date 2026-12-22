"""Exercise the admission rules for local CI receipts."""

import io
import json

import pytest

from scripts.ci import ci_image_dev
from scripts.ci.ci_image_receipt import read_receipt, validate_receipt

pytestmark = pytest.mark.unit
TREE = "b" * 40


def admit(report):
    receipt = read_receipt(io.StringIO(json.dumps(report)))
    validate_receipt(receipt, tree=TREE, required={"lint"})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"tree": "f" * 40}, "tree differs"),
        ({"dirty": True}, "dirty tree"),
        ({"lanes": {}}, "required check lint did not run"),
        (
            {"lanes": {"lint": {"result": "fail"}}},
            "required check lint failed",
        ),
        ({"result": "fail"}, "contains a failed result"),
    ],
)
def test_receipt_admission_rejects_invalid_evidence(changes, message):
    local = ci_image_dev.receipt(
        ci_image_dev.ROOT,
        {"commit": "a" * 40, "tree": TREE, "base": "c" * 40},
        "pull_request",
        "sha256:" + "d" * 64,
    )
    local.update(result="pass", lanes={"lint": {"result": "pass"}})
    admit(local)
    with pytest.raises(ValueError, match=message):
        admit(local | changes)


def test_partial_receipt_is_refused_as_full_evidence():
    receipt = {
        "tree": TREE,
        "lanes": {"lint": {"result": "pass"}},
        "result": "pass",
    }
    validate_receipt({**receipt, "partial": False}, tree=TREE)
    with pytest.raises(ValueError, match="partial receipt"):
        validate_receipt({**receipt, "partial": True}, tree=TREE)
