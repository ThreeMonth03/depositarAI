import json
import os
import sys
from pathlib import Path


def main():
    module = sys.argv.index("-m") if "-m" in sys.argv else -1
    if module > 0 and sys.argv[module + 1] == "pip":
        arguments = sys.argv[module + 2 :]
        record = {"python_flags": sys.argv[1:module], "arguments": arguments}
        if arguments[0] == "install":
            lock_path = Path(arguments[arguments.index("-r") + 1])
            record.update(
                requirements=lock_path.read_text(), temporary=str(lock_path)
            )
        with open(
            os.environ["PIP_CAPTURE_LEDGER"], "a", encoding="utf-8"
        ) as log:
            print(json.dumps(record), file=log)
        if arguments == ["check"]:
            raise SystemExit(int(os.environ["PIP_CAPTURE_CHECK_STATUS"]))
        return

    interpreter = os.environ["PIP_CAPTURE_INTERPRETER"]
    os.execv(interpreter, [interpreter, *sys.argv[1:]])


if __name__ == "__main__":
    main()
