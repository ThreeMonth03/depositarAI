"""Run the copied heartbeat with saved pages instead of a site."""

import json
import runpy
import sys

main = runpy.run_path("heartbeat.py")["main"]
pages = json.loads(sys.argv[1])


def fetch(url, method="GET", body=None, ca=None):
    if method == "POST":
        print(url, body, file=sys.stderr)
        return 200, "text/plain", b"OK"
    status, kind, content = pages[url.removeprefix("site") or "/"]
    return status, kind, content.encode()


main.__globals__.update(fetch=fetch, ping_url=lambda: "ping")
sys.argv = ["heartbeat.py", "website"]
sys.exit(main())
