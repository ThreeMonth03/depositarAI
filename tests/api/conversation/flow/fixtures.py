"""Read the installed graph and describe a route through it."""

import yaml

from depositarai.api.conversation.agents.load import DEFAULT
from depositarai.operations.shared.paths import repository_root
from tests.support.site_flow import Route

CHINESE_WORDS = repository_root() / "docs/guide/flow.zh-TW.yaml"
SITE_FLOW = repository_root() / "tests/fixtures/site_flow"


def rows(name="message"):
    return yaml.safe_load(DEFAULT.read_bytes())[name]


def message_path(result: Route):
    visited = [f"{name} —{port}→" for name, port in result.steps]
    reply = result.reply
    ending = reply.reason if reply.reason != "none" else reply.status
    return " ".join([*visited, ending])
