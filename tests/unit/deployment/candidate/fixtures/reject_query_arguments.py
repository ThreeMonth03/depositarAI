import runpy
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    arguments = sys.argv[2:]
    sys.path.insert(0, str(root))
    from search.operations.deployment.candidate import controller

    def forbidden(*args, **kwargs):
        raise AssertionError("rejected arguments reached an operation")

    controller.operate = controller._query_stdin = forbidden
    launcher = root / "scripts/share_search_backend.py"
    sys.argv = [str(launcher), *arguments]
    runpy.run_path(str(launcher), run_name="__main__")


if __name__ == "__main__":
    main()
