"""Emulate k3s notice operations using files beside the executable."""

import json
import sys
from pathlib import Path


def patch_config_map(path):
    current = json.loads(path.read_text())
    for field, update in json.load(sys.stdin).items():
        entries = current.setdefault(field, {})
        for key, value in update.items():
            if value is None:
                entries.pop(key, None)
            else:
                entries[key] = value
    path.write_text(json.dumps(current))


def main():
    root = Path(__file__).parent
    assert sys.argv[1:5] == [
        "--kubeconfig",
        str(root / "fixture config"),
        "--namespace",
        "fixture",
    ]
    args = sys.argv[5:]
    with (root / "calls").open("a") as calls:
        calls.write(json.dumps(args) + "\n")
    if (root / "failure").read_text() in args:
        sys.exit("private kubectl error")

    config_map = root / "config-map.json"
    if args == ["get", "deployment/web", "-o", "json"]:
        print((root / "deployment.json").read_text())
    elif args == ["get", "configmap/custom-notice", "-o", "json"]:
        print(config_map.read_text())
    elif args == [
        "patch",
        "configmap/custom-notice",
        "--type=merge",
        "--patch-file",
        "/dev/stdin",
    ]:
        patch_config_map(config_map)
    else:
        sys.exit("unexpected command")


if __name__ == "__main__":
    main()
