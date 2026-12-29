"""Give the agents of an operator to the site, and read them as a Pod does."""

import base64
import copy
import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from depositarai.api.conversation.agents import load
from depositarai.api.conversation.wire.agent_settings import (
    NEAR,
    SECRET,
    read_settings,
)
from depositarai.api.shared import model_service
from depositarai.operations.deployment.refresh import record as refresh
from depositarai.operations.deployment.release.run import Release
from depositarai.operations.shared import kubernetes_yaml
from depositarai.operations.shared.paths import repository_root
from depositarai.transport.http import ADDRESS
from tests.deployment.k3s.chart.render import (
    CHART,
    assert_restricted,
    helm,
    validate,
)
from tests.deployment.k3s.chart.test_my_site import render as render_chart

from . import test_run
from .test_run import installed, refused, render, replace_key, templates

# The machine, the settings of the site and its folder
file, folder, machine = test_run.file, test_run.folder, test_run.machine
EXAMPLE = Path(__file__).parents[1] / "fixtures/agents"
STEP = repository_root() / "tests/api/conversation/fixtures/our_datasets.py"


@pytest.fixture
def agents(tmp_path, file, machine):
    """Name a folder with agents in the settings of the site."""
    agents = file.parent / "my-agents"
    shutil.copytree(EXAMPLE, agents)
    # What an editor and Python leave behind stays here.
    (agents / ".notes").mkdir()
    (agents / "__pycache__").mkdir()
    with file.open("a") as settings:
        settings.write(f"agents: {{folder: {agents}}}\n")
    machine.objects["secret", "maps-key"] = {"data": {"key": "a2V5LTE="}}
    return agents


def without_a_language_model(file):
    site = yaml.safe_load(file.read_text())
    site["models"] = {"answer": None}
    file.write_text(yaml.safe_dump(site))


def deployment(text, name):
    [row] = [
        row
        for row in kubernetes_yaml.objects(text)
        if row["kind"] == "Deployment" and row["metadata"]["name"] == name
    ]
    return row["spec"]


def content(mount, volumes, secrets):
    """Return the files that a container finds because of this mount."""
    volume = volumes[mount["name"]]
    if "projected" in volume:
        found = {
            item["path"]: secrets[row["secret"]["name"]]["data"][item["key"]]
            for row in volume["projected"]["sources"]
            for item in row["secret"]["items"]
        }
    else:
        name = volume.get("secret", {}).get("secretName")
        found = secrets.get(name, {"data": {}})["data"]
    path = mount["mountPath"]
    if key := mount.get("subPath"):
        return {path: found[key]} if key in found else {}
    return {f"{path}/{name}": text for name, text in found.items()}


def start(spec, secrets, root):
    """Write what the first container finds, and return its environment."""
    pod = spec["template"]["spec"]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    [main], [copies] = pod["containers"], pod["initContainers"]
    files = {}
    for mount in copies["volumeMounts"]:
        files |= content(mount, volumes, secrets)
    # The first program copies these to a place that only the site can read.
    private = {Path(path).name: text for path, text in files.items()}
    files, own = {}, {}
    for mount in main["volumeMounts"]:
        if mount["name"] != "private-files":
            files |= content(mount, volumes, secrets)
        elif mount["subPath"] in private:
            own[mount["mountPath"]] = private[mount["subPath"]]
    for path, text in (files | own).items():
        target = root / path.removeprefix("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(text))
        # Kubernetes lets the whole group read what it mounts itself.
        target.chmod(0o400 if path in own else 0o440)
    return {row["name"]: row["value"] for row in main["env"]}


def secrets_of(machine):
    return {
        name: row
        for (kind, name), row in machine.objects.items()
        if kind == "secret"
    }


def new_slot(spec, _before):
    """Return the API that the nightly refresh starts."""
    slot = {"slot": "b" * 16, "bundle_id": "c" * 64, "manifest": "d" * 64}
    return refresh.candidate_spec(copy.deepcopy(spec), "claim", slot)


def served_slot(spec, before):
    """Return the API of an older night after a release with these settings."""

    def kube(*words):
        *_, change = json.loads(words[words.index("-p") + 1])
        return json.dumps({"spec": change["value"]}).encode()

    metadata = {"name": "conversation-api-1", "uid": "1"}
    old = {"metadata": metadata, "spec": new_slot(before, None)}
    release = Mock(kube=kube)
    return Release.routed_candidate(release, old, {"spec": spec})["spec"]


@pytest.mark.parametrize(
    "slot", [lambda spec, _before: spec, new_slot, served_slot]
)
def test_the_site_reads_what_the_operator_wrote(
    machine,
    file,
    agents,
    tmp_path,
    monkeypatch,
    slot,
):
    # The site runs already. The operator stores a key and adds the agents.
    settings = file.read_text()
    key = machine.objects.pop(("secret", "maps-key"))
    file.write_text(settings.replace("agents: {folder", "#"))
    installed(file)
    before = render(tmp_path, machine.releases[-1][1], file)
    machine.objects["secret", "maps-key"] = key
    file.write_text(settings)
    installed(file)
    text = render(tmp_path, machine.releases[-1][1], file)
    assert validate(text).returncode == 0
    for pod in test_run.pods(text).values():
        assert_restricted(unittest.TestCase(), pod)
    secrets = secrets_of(machine)
    name = "conversation-api"
    spec = slot(deployment(text, name), deployment(before, name))
    api, web = tmp_path / "api", tmp_path / "web"
    path = start(spec, secrets, api)[load.VARIABLE]
    monkeypatch.setenv(load.VARIABLE, f"{api}{path}")
    monkeypatch.setattr(model_service, "KEYS", api / "run/secrets")
    # Another test may have loaded a module with this name.
    monkeypatch.delitem(load.sys.modules, "my_places", raising=False)
    found = load.extensions_from_environment()
    assert [*found.agents] == ["places", "parrot"]
    assert found.tools["place"].code.run(None) == {
        "maps": ["https://maps.example/v1", "key-1"],
        "my_own": ["http://ollama.models.svc:11434", ""],
    }
    assert found.tools["shout"].code.run(None) == {}
    # The website gets the names, but neither the code nor a key.
    path = start(deployment(text, "web"), secrets, web)["WEB_EXTENSIONS_FILE"]
    assert [*(web / "run/agents").iterdir()] == [web / path[1:]]
    assert not [*web.glob("run/secrets/*_service_key")]
    [places, parrot] = read_settings(f"{web}{path}").data_users(None)["agents"]
    assert places["providers"] == ["Example Maps"]
    assert parrot == {"title": {"zh": "鸚鵡", "en": "Parrot"}, "providers": []}


def test_a_site_without_a_language_model_runs_its_own_steps(
    machine, file, tmp_path, monkeypatch
):
    monkeypatch.setattr(load.sys, "path", load.sys.path.copy())
    monkeypatch.delitem(load.sys.modules, "our_datasets", raising=False)
    steps = file.parent / "agents"
    steps.mkdir()
    shutil.copy(STEP, steps)
    (steps / "extensions.yaml").write_text("{}")
    plan = yaml.safe_load(load.DEFAULT.read_bytes())["literal"]
    plan[-1]["next"] = {"reply": "ours"}
    ours = {"id": "ours", "class": "our_datasets.CountOurs"}
    plan.append({**ours, "next": {"counted": "end"}})
    (steps / "flow.yaml").write_text(yaml.safe_dump({"literal": plan}))
    with file.open("a") as settings:
        settings.write(f"agents: {{folder: {steps}}}\n")
    without_a_language_model(file)
    del machine.objects["secret", "model-key"]
    status, out, err = test_run.invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "literal (flow.yaml)" in out
    installed(file)
    text = render(tmp_path, machine.releases[-1][1], file)
    assert validate(text).returncode == 0
    api = deployment(text, "conversation-api")
    env = start(api, secrets_of(machine), tmp_path / "api")
    assert env["SEARCH_API_LITERAL_SEARCH"] == "1"
    file = f"{tmp_path / 'api'}{env[load.VARIABLE]}"
    monkeypatch.setenv(load.VARIABLE, file)
    found = load.extensions_from_environment(literal=True)
    assert [*found.steps] == ["topic", "edit", "search", "ours"]
    # Without a model, there is no agent that the website could name.
    [web] = deployment(text, "web")["template"]["spec"]["containers"]
    assert "EXTENSIONS_FILE" not in str(web)


@pytest.mark.parametrize("left_out", ["agents", "services", None])
def test_agents_need_a_language_model(machine, file, agents, left_out):
    settings = yaml.safe_load((agents / "extensions.yaml").read_bytes())
    if left_out == "services":
        # An agent can also do without a service.
        settings = {"agents": {"parrot": settings["agents"]["parrot"]}}
        settings["agents"]["parrot"]["tools"] = []
    elif left_out:
        del settings[left_out]
    (agents / "extensions.yaml").write_text(yaml.safe_dump(settings))
    without_a_language_model(file)
    error = refused(file, machine)
    assert "no agent can answer. Write only {} into extensions.yaml" in error


def test_only_the_named_services_can_be_reached(
    machine,
    file,
    agents,
    tmp_path,
):
    installed(file)
    text = render(tmp_path, machine.releases[-1][1], file)
    # The rules cover each slot of the search API.
    api = new_slot(deployment(text, "conversation-api"), None)
    labels = api["template"]["metadata"]["labels"]
    rules = {}
    for row in kubernetes_yaml.objects(text):
        if row["metadata"]["name"].endswith("-service"):
            spec = row["spec"]
            assert spec["policyTypes"] == ["Egress"]
            chosen = spec["podSelector"]["matchLabels"]
            assert chosen and chosen.items() <= labels.items()
            rules[row["metadata"]["name"]] = spec["egress"]
    assert rules == {
        "conversation-api-to-maps-service": public(443),
        "conversation-api-to-my-own-service": cluster("models"),
    }
    file.write_text(file.read_text().replace("agents: {folder", "#"))
    installed(file)
    text = render(tmp_path, machine.releases[-1][1], file)
    assert "/run/agents" not in text and "-service\n" not in text


@pytest.mark.parametrize(
    ("change", "message", "line"),
    [
        (
            lambda f: (f / "extensions.yaml").unlink(),
            "agents check found",
            "wrong: can't read",
        ),
        (
            lambda f: (f / "my_words.py").write_text("import httpx"),
            "agents check found",
            "wrong: tools.place: imports a missing dependency httpx",
        ),
        (lambda f: f.chmod(0o777), "may change /", ""),
        (
            lambda f: (f / "my_words.py").chmod(0o666),
            "my_words.py",
            "",
        ),
        (lambda f: (f / "more").mkdir(), "more can't go to the site", ""),
        (lambda f: (f / "資料.csv").touch(), "資料.csv can't go", ""),
        (
            lambda f: (f / "list.csv").symlink_to("extensions.yaml"),
            "list.csv is a link",
            "",
        ),
        (
            lambda f: (f / "big.csv").write_bytes(bytes(500_000)),
            "agents check found",
            "wrong: the files of the agents have more than 500000 bytes",
        ),
    ],
)
def test_a_mistake_stops_before_anything_changes(
    machine,
    file,
    agents,
    change,
    message,
    line,
    capfd,
):
    change(agents)
    assert message in refused(file, machine)
    assert line in capfd.readouterr().out


def test_preview_with_agents_does_not_need_their_keys(machine, file, agents):
    del machine.objects["secret", "maps-key"]
    before = set(agents.iterdir())
    status, out, err = test_run.invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "also checks the cluster, disk and models" in out
    assert set(agents.iterdir()) == before
    assert not machine.asked and not machine.changes


def test_the_key_of_a_service_must_be_there(machine, file, agents):
    del machine.objects["secret", "maps-key"]
    assert "the Secret named by keySecret has no key" in refused(file, machine)


def test_a_tool_key_restarts_only_the_api(machine, file, agents, tmp_path):
    installed(file)
    before = templates(machine, tmp_path, file)
    machine.questions.clear()
    replace_key(machine, "maps-key", "another-tool-key")
    installed(file)
    after = templates(machine, tmp_path, file)
    assert {n for n in before if before[n] != after[n]} == {"conversation-api"}
    assert not machine.questions
    volumes = after["conversation-api"]["spec"]["volumes"]
    [volume] = [v for v in volumes if v["name"] == "service-keys"]
    [source] = volume["projected"]["sources"]
    version = source["secret"]["name"]
    data = machine.objects["secret", version]["data"]
    assert base64.b64decode(data["key"]) == b"another-tool-key"
    replace_key(machine, "maps-key", "another-tool-key\n")
    installed(file)
    assert templates(machine, tmp_path, file) == after
    assert not machine.questions


@pytest.mark.parametrize("name", ["maps-key", "model-key"])
@pytest.mark.parametrize("key", ["key 1", "key\n1\n", "key-1\n\n", "鍵", "\n"])
def test_a_key_that_the_site_cannot_read_stops_here(
    machine, file, agents, name, key
):
    data = {"key": base64.b64encode(key.encode()).decode()}
    machine.objects["secret", name] = {"data": data}
    error = refused(file, machine)
    assert "the key in the Secret named by keySecret isn't one word" in error
    assert not key.strip() or key.strip() not in error


def public(port):
    # Kubernetes can't allow a host by its name.
    private = ["10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8"]
    private += ["169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16"]
    block = {"cidr": "0.0.0.0/0", "except": private}
    return [{"to": [{"ipBlock": block}], "ports": [{"port": port}]}]


def private(address, port):
    block = {"cidr": f"{address}/32"}
    return [{"to": [{"ipBlock": block}], "ports": [{"port": port}]}]


def cluster(namespace):
    labels = {"kubernetes.io/metadata.name": namespace}
    return [{"to": [{"namespaceSelector": {"matchLabels": labels}}]}]


@pytest.mark.parametrize(
    ("address", "rule"),
    [
        ("https://maps.example/v1/", public(443)),
        ("https://maps.example:8443", public(8443)),
        ("https://192.0.2.7", public(443)),
        ("http://172.20.0.4:8080/a", private("172.20.0.4", 8080)),
        ("https://172.30.0.2", private("172.30.0.2", 443)),
        ("https://172.32.0.1", public(443)),
        ("http://192.168.1.0", private("192.168.1.0", 80)),
        ("http://10.0.0.27.example", public(80)),
        ("http://ollama.models.svc:11434/v1", cluster("models")),
        ("http://ollama.models.svc.cluster.local", cluster("models")),
        ("http://ollama.models.svc.example", public(80)),
        # Names that YAML or the chart could take for something else
        ("http://maps.2027.svc", cluster("2027")),
        ("http://maps.ip.svc", cluster("ip")),
    ],
)
def test_a_service_gets_a_rule_for_its_address(address, rule):
    result = helm("--set-string", f"agents.services.maps.address={address}")
    assert validate(result.stdout).returncode == 0
    [policy] = [
        row
        for row in kubernetes_yaml.objects(result.stdout)
        if row["metadata"]["name"] == "conversation-api-to-maps-service"
    ]
    assert policy["spec"]["egress"] == rule
    assert (rule[0]["to"] == public(1)[0]["to"]) == (
        not NEAR.fullmatch(address)
    )


def test_the_chart_and_the_check_have_the_same_forms():
    schema = json.loads((CHART / "values.schema.json").read_text())
    forms = schema["definitions"]
    assert forms["address"]["pattern"] == f"^({ADDRESS})?$"
    assert forms["secret"]["pattern"] == f"^({SECRET.pattern})?$"
    settings = schema["properties"]["agents"]["properties"]["services"]
    [service] = settings["patternProperties"].values()
    fields = service["properties"]
    assert fields["address"]["$ref"] == "#/definitions/address"
    assert fields["keySecret"]["$ref"] == "#/definitions/secret"


def test_the_package_can_fill_its_budget_exactly(agents, monkeypatch):
    from depositarai.operations.deployment.install import agents as package
    from depositarai.operations.shared import agent_files

    files = [item for item in agents.iterdir() if item.is_file()]
    settings = yaml.safe_load((agents / package.SETTINGS).read_bytes())
    size = sum(item.stat().st_size for item in files)
    monkeypatch.setattr(
        agent_files, "MAX_BYTES", size + len(json.dumps(settings).encode())
    )
    assert package.read(agents)[0]["agents"]["kind"] == "Secret"


def test_agents_count_from_the_settings_file(
    machine, file, agents, monkeypatch
):
    text = file.read_text().replace(str(agents), agents.name)
    file.write_text(text)
    monkeypatch.chdir(agents)
    test_run.installed(file)
    assert (
        "secret",
        machine.releases[-1][1]["inputs"]["agents"],
    ) in machine.objects


@pytest.mark.parametrize(
    "name", ["../outside", "link", "agents/../../outside"]
)
def test_relative_agents_stay_inside_the_site(machine, file, name):
    file.with_name("link").symlink_to(file.parent.parent)
    with file.open("a") as settings:
        settings.write(f"agents: {{folder: {name}}}\n")
    error = test_run.refused(file, machine)
    assert "agents.folder" in error


def test_a_site_without_agents_gets_nothing_for_them():
    assert "extensions" not in render_chart().lower()


@pytest.mark.parametrize("folder_name", ["site", "agents"])
def test_preview_warns_about_unused_yaml(machine, file, agents, folder_name):
    folder = file.parent if folder_name == "site" else agents
    (folder / "flows.yaml").write_text("[broken")
    (folder / "extensons.yaml").write_text("{}")
    (folder / "messages.yaml").write_text("{}")
    status, out, err = test_run.invoke(file, "--check")
    assert status == 0
    assert "flows.yaml" in err and "flow.yaml" in err
    assert "extensons.yaml" in err and "extensions.yaml" in err
    assert "messages.yaml" not in err + out
    for name in ("message", "literal", "summary"):
        assert f"{name} (built-in)" in out
    assert not machine.changes and not machine.asked


def test_preview_names_the_source_of_each_flow(machine, file, agents):
    default = yaml.safe_load(load.DEFAULT.read_bytes())
    flow = {name: default[name] for name in ("literal", "summary")}
    (agents / "flow.yaml").write_text(yaml.safe_dump(flow))
    status, out, err = test_run.invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "message (built-in)" in out
    assert "literal (flow.yaml)" in out and "summary (flow.yaml)" in out
    assert "my_places" not in out and "maps-key" not in out


def test_preview_of_a_site_without_agents(machine, file):
    (file.parent / "flows.yaml").write_text("[broken")
    status, out, err = test_run.invoke(file, "--check")
    assert status == 0 and "flows.yaml" in err
    for name in ("message", "literal", "summary"):
        assert f"{name} (built-in)" in out
