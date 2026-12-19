"""Measure a test child running with Python -I -S."""

import runpy
import sys

if __name__ == "__main__":
    sys.path.insert(0, sys.argv.pop(1))
    from coverage import Coverage

    sys.path.pop(0)
    cov = Coverage(data_file=sys.argv.pop(1), data_suffix=True)
    cov.set_option("run:patch", [])
    sys.argv.pop(0)
    try:
        with cov.collect():
            runpy.run_path(sys.argv[0], run_name="__main__")
    finally:
        cov.save()
