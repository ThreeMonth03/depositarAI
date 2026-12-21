"""Check that the nginx fixture mount contains all VM config dependencies."""

import re
import shlex

import pytest

from tests.integration.public_entry.test_k3s_office import (
    local_config,
    render_vm,
)

pytestmark = pytest.mark.unit


def test_vm_config_references_files_inside_the_mount(tmp_path):
    vm_dir = tmp_path.resolve() / "tls" / "vm"
    vm_dir.mkdir(parents=True)
    config = local_config(
        vm_dir, render_vm(vm_dir, 29443), "ngx_http_js_module.so", 18443
    )

    directives = re.findall(
        r"^\s*(?:js_import|include)\s+([^;]+);", config, re.M
    )
    assert directives
    for args in directives:
        path = vm_dir / shlex.split(args)[-1]
        assert path.is_file(), path
        assert path.resolve().is_relative_to(vm_dir), path
