"""Record the commands of check-api-image.sh and fail the requested one."""

import json
import os
import sys
from pathlib import Path

IMAGE = "sha256:" + "a" * 64
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
with Path(os.environ["CI_FAKE_TRACE"]).open("a") as trace:
    trace.write(json.dumps([tool, *args]) + "\n")
failure = os.environ.get("CI_FAKE_FAILURE", "")
if failure and failure in " ".join(args):
    sys.exit(23)
if args[:2] == ["-B", "scripts/ci/images/registry.py"]:
    os.execv(sys.executable, [sys.executable, *args])
if "--metadata-file" in args:
    identity = os.environ.get("CI_FAKE_IMAGE", IMAGE)
    Path(args[args.index("--metadata-file") + 1]).write_text(
        json.dumps({args[-1]: {"containerimage.config.digest": identity}})
    )
