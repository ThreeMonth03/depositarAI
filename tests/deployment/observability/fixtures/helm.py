#!/usr/bin/env python3
"""Stand in for Helm: render the chart instead of installing it.

An update with ``--reset-then-reuse-values`` keeps what was installed, and
``get`` shows it.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path(os.environ["HOME"])
OPTIONS, MANIFEST = HOME / "installed.json", HOME / "installed.yaml"
WITHOUT_VALUE = {"--install", "--wait", "--reset-then-reuse-values"}


def helm(*words):
    subprocess.run([os.environ["REAL_HELM"], *words], check=True)


def upgrade(*words):
    """Save the values of the user, and render the chart with them."""
    kept = []
    if "--reset-then-reuse-values" in words:
        kept = json.loads(OPTIONS.read_text())
    words = [word for word in words if word not in WITHOUT_VALUE]
    if "--timeout" in words:
        at = words.index("--timeout")
        del words[at : at + 2]
    chart, options = words[:2], words[2:]
    values = []
    for at, word in enumerate(options):
        if word == "-f":
            # Helm keeps the values, whatever happens to the file.
            copy = HOME / f"values-{len(list(HOME.glob('values-*')))}.yaml"
            shutil.copy(options[at + 1], copy)
            values += [word, str(copy)]
        elif word == "--set-string":
            values += [word, options[at + 1]]
    namespace = options[options.index("--namespace") + 1]
    OPTIONS.write_text(json.dumps([*kept, *values]))
    with MANIFEST.open("w") as file:
        subprocess.run(
            [
                *(os.environ["REAL_HELM"], "template", *chart),
                *("--namespace", namespace, "--kube-version", "1.36.7"),
                *(*kept, *values),
            ],
            stdout=file,
            check=True,
        )


action = sys.argv[1:3]
if action == ["get", "values"]:
    print(os.environ["SITE_VALUES"])
elif action == ["get", "manifest"]:
    print(MANIFEST.read_text())
elif action[0] == "upgrade":
    upgrade(*sys.argv[2:])
else:
    helm(*sys.argv[1:])
