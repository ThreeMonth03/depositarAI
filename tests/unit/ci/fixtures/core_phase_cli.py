import json
import os
import sys
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
if tool == "python3" and args == ["scripts/validate_catalog_compose.py"]:
    sys.stdin.read()
logged = args.copy()
context_build = tool == "docker" and args[:2] == ["buildx", "build"]
context_check = tool == "python3" and "check_api_context(Path" in " ".join(
    args
)
if context_build:
    position = args.index("--output") + 1
    logged[position] = "type=local,dest=" + Path(args[position]).name
if context_check:
    logged[-1] = Path(*Path(args[-1]).parts[-2:]).as_posix()
if "--iidfile" in args:
    position = args.index("--iidfile") + 1
    logged[position] = Path(args[position]).name
with open(os.environ["CI_FAKE_TRACE"], "a") as trace:
    trace.write(json.dumps({"tool": tool, "argv": logged}) + "\n")
failure = os.environ.get("CI_FAKE_FAILURE", "")
if tool == "shellcheck":
    sys.exit(22 if failure == "shellcheck" else 0)
if tool == "python3":
    if any("import BUILD_RECIPES, PLATFORM" in arg for arg in args):
        print("linux/amd64 deploy/docker/api/Dockerfile .")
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
    if args[:1] == ["build"]:
        tag = args[args.index("-t") + 1]
        if failure == "build-" + tag:
            print("fixture Python build refused", file=sys.stderr)
            sys.exit(29)
        if failure == "api-build":
            sys.exit(20)
        if "--iidfile" in args:
            iid_path = Path(args[args.index("--iidfile") + 1])
            digit = "a" if tag.endswith("conversation:ci") else "b"
            identity = "sha256:" + digit * 64
            if failure == "image-id-" + tag:
                identity = tag
            iid_path.write_text(identity)
    if args[:1] == ["compose"] and failure == "compose":
        sys.exit(23)
    if args[:1] == ["run"]:
        if "image and not dedicated" in args and failure == "api-tests":
            sys.exit(21)
