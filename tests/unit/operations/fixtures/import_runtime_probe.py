import sys


def main():
    sys.path.insert(0, sys.argv[1])
    from search.api.shared import peers
    from search.operations.shared import runtime_probe

    assert runtime_probe.service_address is peers.service_address
    for name in (
        "search.api.worker",
        "search.api.selector",
        "search.api.shared.config",
        "search.api.retrieval.fess",
        "fastapi",
        "django",
        "rest_framework",
        "adrf",
        "pydantic",
        "torch",
    ):
        assert not any(
            key == name or key.startswith(name + ".") for key in sys.modules
        ), name


if __name__ == "__main__":
    main()
