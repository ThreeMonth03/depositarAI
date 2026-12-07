"""Define the private native trace path and mount contract."""

from pathlib import PurePosixPath


TARGET = "/run/depositar/traces"
FIELD = "trace_directory"
INPUTS = "trace_protected_inputs"


def source_path(value):
    if (
        type(value) is not str
        or not 1 <= len(value) <= 4096
        or any(ord(char) <= 32 or char in "\x7f:$," for char in value)
    ):
        raise ValueError("release_trace_directory_invalid")
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or path.anchor != "/"
        or path == PurePosixPath("/")
        or str(path) != value
        or ".." in path.parts
        or path.parts[1] in {"dev", "proc", "sys", "run"}
        or path == PurePosixPath("/var")
        or path.is_relative_to("/var/run")
        or path.name.endswith(("docker.sock", "containerd.sock"))
    ):
        raise ValueError("release_trace_directory_invalid")
    return path


def require_separate(source, paths):
    # Linux resolves two leading slashes to the same root.
    protected = (PurePosixPath("/" + str(path).lstrip("/")) for path in paths)
    if any(
        source.is_relative_to(path) or path.is_relative_to(source)
        for path in protected
    ):
        raise ValueError("release_trace_directory_overlaps_input")


def configure(directory, environment, volumes):
    """Append the same environment and mount to rendered and verified plans."""
    source = source_path(directory)
    environment["WEB_TRACE_ROOT"] = TARGET
    volumes.append(
        {
            "type": "bind",
            "source": str(source),
            "target": TARGET,
            "read_only": False,
            "bind": {"create_host_path": False},
        }
    )
