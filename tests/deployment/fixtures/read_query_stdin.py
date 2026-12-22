import hashlib
import json
import os
import sys

payload = json.loads(sys.stdin.buffer.read(4097))
text = payload["query"]
assert text not in repr(sys.argv)
assert text not in repr(dict(os.environ))
print(
    json.dumps(
        {
            "result": {
                "revision": payload["revision"],
                "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
            },
            "context_used": {},
        }
    )
)
