import sys
from pathlib import Path


def main():
    source, fifo = sys.argv[1:]
    sys.path.insert(0, source + "/src")
    from depositarai.secrets import read_secret

    try:
        read_secret(Path(fifo))
    except ValueError as error:
        assert str(error) == "invalid secret file"
        print("fifo rejected")
    else:
        raise AssertionError("FIFO accepted as a private key")


if __name__ == "__main__":
    main()
