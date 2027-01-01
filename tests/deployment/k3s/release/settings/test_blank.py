"""A blank setting has its default value, as if its line were missing."""

import copy
from collections import defaultdict

import pytest
import yaml

from depositarai.operations.deployment.release import settings
from depositarai.serialization import strict_json

SCHEMA = strict_json((settings.CHART / "values.schema.json").read_bytes())
DEFAULTS = yaml.safe_load((settings.CHART / "values.yaml").read_text())
SERVICE = {"api": "openai", "address": "https://models.example/v1"}
SITE = {
    "models": {
        "answer": SERVICE | {"model": "m", "provider": "Example Ltd."},
        "scope": {"use": "answer"},
        "question": SERVICE | {"model": "m", "provider": "own"},
        "summary": SERVICE | {"model": "m", "provider": "Example Ltd."},
    },
    "refresh": {"enabled": True},
    "site": {
        "address": "https://ckan.example.org",
        "name": {"zh": "開放資料", "en": "Open Data"},
    },
}


def _settings_below(node):
    """Return the settings below this one, also below a name of your own."""
    names = [node.get("$ref"), *(row["$ref"] for row in node.get("allOf", []))]
    found = {}
    for name in filter(None, names):
        found |= _settings_below(
            SCHEMA["definitions"][name.rpartition("/")[2]]
        )
    if isinstance(free := node.get("additionalProperties"), dict):
        found["web"] = free
    own = node.get("properties", {})
    return found | {name: own[name] for name in own if own[name] is not False}


def _optional(node, defaults, path=()):
    """Yield the path of each setting that a site may leave blank."""
    for name, field in _settings_below(node).items():
        default = defaults.get(name) if isinstance(defaults, dict) else None
        place, below = (*path, name), _settings_below(field)
        # The commands fill in the first kind. A blank switch gets a question.
        if field.get("x-owner") or isinstance(default, bool):
            continue
        generated = any(child.get("x-owner") for child in below.values())
        asked = place in (("models", "answer"), ("refresh",))
        if not (generated or asked):
            yield place
        yield from _optional(field, default, place)


def _blank(paths):
    values = copy.deepcopy(SITE)
    for *tables, name in paths:
        table = values
        for part in tables:
            table = table.setdefault(part, {})
        table.setdefault(name)
    return values


def _filled(values):
    """Leave out the tables that have nothing."""
    if not isinstance(values, dict):
        return values
    rows = {name: _filled(value) for name, value in values.items()}
    return {name: value for name, value in rows.items() if value != {}}


SECTIONS = defaultdict(list)
for setting in _optional(SCHEMA, DEFAULTS):
    SECTIONS[setting[0]].append(setting)


@pytest.fixture
def read(tmp_path):
    """Read a site's file as the preview and as the release do."""

    def give(values):
        file = tmp_path / "site.yaml"
        text = yaml.safe_dump(values)
        file.write_text(text.replace(": null\n", ":\n"))
        options = ["-f", str(file)]
        preview = settings.site_overrides("site", options, install=True)
        release = settings._release_values("site", tmp_path, options)
        return _filled(preview), _filled(release)

    return give


@pytest.mark.parametrize("section", SECTIONS)
def test_a_blank_setting_has_its_default(read, section):
    expected, paths = read(SITE), {*SECTIONS[section]}
    tables = {path[:-1] for path in paths}
    assert read(_blank(paths - tables)) == expected
    for table in paths & tables - {(name,) for name in SITE}:
        assert read(_blank([table])) == expected


def test_an_old_table_may_be_blank(read):
    assert read(SITE | {"cutover": None, "trace": None}) == read(SITE)
