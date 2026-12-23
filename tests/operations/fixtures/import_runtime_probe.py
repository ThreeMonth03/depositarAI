import sys


def main():
    sys.path.insert(0, sys.argv[1] + "/src")
    from depositarai.api.shared import peers
    from depositarai.operations.shared import runtime_probe

    assert runtime_probe.service_address is peers.service_address
    for name in (
        "depositarai.api.worker",
        "depositarai.api.selector",
        "depositarai.api.shared.config",
        "depositarai.api.retrieval.fess",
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
