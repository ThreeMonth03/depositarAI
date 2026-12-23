"""Lint rendered YAML carried as strings in Helm ConfigMaps."""

import sys
from pathlib import Path

import yaml
from yamllint import linter
from yamllint.config import YamlLintConfig


def config_documents(manifest):
    for resource in yaml.safe_load_all(manifest.read_text()):
        if not resource or resource.get("kind") != "ConfigMap":
            continue
        for key, content in resource.get("data", {}).items():
            if key.endswith((".yaml", ".yml")):
                yield (
                    f"{manifest}:{resource['metadata']['name']}:{key}",
                    content,
                )


def main(directory):
    config = YamlLintConfig(file=".yamllint.yml")
    failed = False
    for manifest in sorted(Path(directory).glob("*.yaml")):
        for path, content in config_documents(manifest):
            for problem in linter.run(content, config):
                print(f"{path}:{problem}")
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
