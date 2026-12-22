import json
import os
import sys

keys = json.loads(sys.argv[1])
record = {
    "cwd": os.getcwd(),
    "stdin": sys.stdin.read(),
    "environment": {key: os.environ.get(key) for key in keys},
}
sys.stdout.buffer.write(json.dumps(record).encode() + b"\r\nsecond\rthird\n")
sys.stderr.buffer.write(b"private warning\r\n")
