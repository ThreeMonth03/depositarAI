import json
import os
import sys
from pathlib import Path

with Path(os.environ["DEPOSITAR_IMPORT_GATE_CALL_LOG"]).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
Path(os.environ["DEPOSITAR_IMPORT_GATE_PROBE"]).write_bytes(
    sys.stdin.buffer.read()
)
print("fake Docker: imports accepted")
sys.exit(int(os.environ.get("DEPOSITAR_IMPORT_GATE_EXIT_CODE", "0")))
