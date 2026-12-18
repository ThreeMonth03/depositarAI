import json
import os
import sys
from pathlib import Path

root = Path(os.environ["FRONTEND_FIXTURE_ROOT"])
arguments = sys.argv[1:]
with (root / "calls.jsonl").open("a", encoding="ascii") as stream:
    stream.write(json.dumps(arguments) + "\n")


def change_admission(stage):
    if os.environ["FRONTEND_FIXTURE_FAULT"] != stage:
        return
    marker = root / (stage + ".injected")
    if marker.exists():
        return
    admission = root / "intranet-allow.conf"
    admission.chmod(0o600)
    admission.write_text("allow all;\n", encoding="ascii")
    admission.chmod(0o444)
    marker.touch(mode=0o600)


if arguments[0] == "build":
    if sys.stdin.buffer.read() != b"fixture archive\n":
        raise SystemExit("missing Git archive fixture")
    change_admission("build")
elif arguments[0] == "compose":
    if arguments[-3:] == ["config", "--format", "json"]:
        print((root / "compose.json").read_text(encoding="ascii"))
    elif arguments[-2:] == ["config", "--quiet"]:
        pass
    elif "stop" in arguments:
        change_admission("stop")
    elif "up" in arguments or arguments[-1] in ("down", "ps"):
        pass
    else:
        raise SystemExit("unexpected Compose fixture command")
else:
    raise SystemExit("unexpected Docker fixture command")
