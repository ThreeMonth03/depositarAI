import os
import sys
from pathlib import Path


def main():
    sys.path.insert(0, sys.argv[2] + "/src")
    from depositarai import private_io
    from depositarai.operations.catalog.writer import Intents

    link = os.link

    def interrupted(*args, **kwargs):
        link(*args, **kwargs)
        os._exit(75)

    os.link = interrupted
    fd = private_io.open_directory(Path(sys.argv[1]), create=True)
    Intents(fd, "a" * 64).intend(
        {"dataset_id": "fixture", "content": ["text"]}
    )


if __name__ == "__main__":
    main()
