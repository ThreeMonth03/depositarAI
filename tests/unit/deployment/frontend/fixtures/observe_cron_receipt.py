import json
import os
import sys
from datetime import datetime
from pathlib import Path


def main():
    root, state, mode = sys.argv[1:]
    sys.path.insert(0, root)
    from search.operations.deployment.frontend.alert import (
        AlertMonitorError,
        MockSink,
        replay_cron_receipt,
    )

    receipt, output, now, ttl = json.load(sys.stdin)
    sink = MockSink()

    def send(event):
        sink(event)
        if mode == "interrupt":
            print(json.dumps(event), flush=True)
            os._exit(71)

    try:
        status = replay_cron_receipt(
            Path(state),
            receipt.encode(),
            output.encode(),
            now=datetime.fromisoformat(now),
            ttl_seconds=ttl,
            sink=send,
        ).status
    except AlertMonitorError as error:
        status = str(error)
    print(json.dumps([status, list(sink.events.values())]))


if __name__ == "__main__":
    main()
