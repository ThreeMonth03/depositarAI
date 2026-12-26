"""Check which words of a shell example get a color in the handbook."""

from runpy import run_path

import pytest
from pygments.lexers import get_lexer_by_name
from pygments.token import Name

from depositarai.operations.shared.paths import repository_root


@pytest.fixture(name="lexer", scope="module")
def shell_lexer():
    module = run_path(str(repository_root() / "docs/theme/shell_colors.py"))
    return get_lexer_by_name("bash", filters=[module["ShellColors"]()])


@pytest.mark.parametrize(
    ("example", "commands", "options"),
    [
        ("git clone --depth 1 URL", ["git"], ["--depth"]),
        ("sudo install -m 0600 a b", ["sudo", "install"], ["-m"]),
        ("A=~/b kubectl get pods | grep -v x", ["kubectl", "grep"], ["-v"]),
        ('A="$HOME/b" B=$C env jq . -', ["env", "jq"], []),
        ("$KUBECTL get pods; echo sudo install", ["echo"], []),
        ("ps -u $(id -u) \\\n --sort x", ["ps", "id"], ["-u", "-u", "--sort"]),
        ("f() { helm list; } || { echo x; }", ["f", "helm", "echo"], []),
        ("make test && cd ~/{one,two}", ["make", "cd"], []),
        ("for x in a; do test -f $x; done", ["test"], ["-f"]),
        ("while read -r a; do echo a; done", ["read", "echo"], ["-r"]),
        ("cat <<'END'\nfirst --second\nEND\nls", ["cat", "ls"], []),
        ("# git -a\nls", ["ls"], []),
    ],
)
def test_commands_and_options_stand_out(lexer, example, commands, options):
    words = list(lexer.get_tokens(example))
    assert "".join(text for _, text in words) == f"{example}\n"
    assert [text for kind, text in words if kind is Name.Function] == commands
    assert [text for kind, text in words if kind is Name.Attribute] == options
