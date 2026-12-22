import json
import os
import sys
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
if tool == "python3" and args == ["scripts/validate_catalog_compose.py"]:
    sys.stdin.read()
logged = args.copy()
bake = tool == "docker" and args[:2] == ["buildx", "bake"]
context_build = bake and args[-1] == "api-context"
context_check = tool == "python3" and "check_api_context(Path" in " ".join(
    args
)
if context_build:
    logged = [
        arg.rsplit("=", 1)[0] + "=" + Path(arg.rsplit("=", 1)[1]).name
        if arg.startswith(("api-context.output=", "fs.write="))
        else arg
        for arg in args
    ]
if "--metadata-file" in args:
    position = args.index("--metadata-file") + 1
    logged[position] = Path(args[position]).name
if args[:3] == ["-B", "scripts/ci/registry.py", "image-id"]:
    logged[3] = Path(args[3]).name
if context_check:
    logged[-1] = Path(*Path(args[-1]).parts[-2:]).as_posix()
with open(os.environ["CI_FAKE_TRACE"], "a") as trace:
    trace.write(json.dumps({"tool": tool, "argv": logged}) + "\n")
failure = os.environ.get("CI_FAKE_FAILURE", "")
if tool == "shellcheck":
    sys.exit(22 if failure == "shellcheck" else 0)
if tool == "python3":
    if context_check:
        sys.exit(26 if failure == "api-context" else 0)
    if args[:2] == ["-B", "scripts/ci/registry.py"]:
        os.execv(sys.executable, [sys.executable, *args])
    if args == ["scripts/ci/search_syntax.py"]:
        sys.exit(18 if failure == "syntax" else 0)
    if args == ["scripts/validate_catalog_compose.py"]:
        sys.exit(19 if failure == "config" else 0)
    if args == ["-B", "-m", "scripts.ci.api_payload", "verify"]:
        sys.exit(24 if failure == "api-payload" else 0)
    if "pytest" in args and failure == "host":
        sys.exit(17)
if tool == "docker":
    if context_build:
        sys.exit(25 if failure == "context-export" else 0)
    if bake:
        if failure == "build-" + args[-1]:
            print("fixture Python build refused", file=sys.stderr)
            sys.exit(29)
        if failure == "api-build":
            sys.exit(20)
        target = args[-1]
        runtime = target == "conversation-api"
        tag = "depositar-search-" + (
            "conversation:ci" if runtime else "api:ci"
        )
        identity = "sha256:" + ("a" if runtime else "b") * 64
        if failure == "image-id-" + tag:
            identity = tag
        metadata = Path(args[args.index("--metadata-file") + 1])
        metadata.write_text(
            json.dumps({target: {"containerimage.config.digest": identity}})
        )
    if args[:1] == ["compose"] and failure == "compose":
        sys.exit(23)
    if args[:1] == ["run"]:
        if "--search-image" in args and failure == "api-tests":
            sys.exit(21)
