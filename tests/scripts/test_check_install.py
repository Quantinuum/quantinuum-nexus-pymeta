"""Check that installation checks resolve packages only from PyPI and that pip
can install the SDK on every supported Python version."""

import os
from unittest.mock import Mock

import pytest

import check_install


def test_commands_use_the_repository_configuration_without_overrides(monkeypatch):
    for variable in check_install.SOURCE_VARIABLES:
        monkeypatch.setenv(variable, "https://private.example/simple")
    monkeypatch.setenv("UV_CONFIG_FILE", "/home/user/uv.toml")
    monkeypatch.setenv("PIP_INDEX_URL", "https://private.example/simple")
    monkeypatch.setenv("PIP_CONFIG_FILE", "/home/user/pip.conf")
    run = Mock()
    monkeypatch.setattr("subprocess.run", run)

    check_install.run("uv", "build")

    environment = run.call_args.kwargs["env"]
    assert environment["UV_CONFIG_FILE"] == str(check_install.ROOT / "uv.toml")
    assert not set(check_install.SOURCE_VARIABLES) & set(environment)
    assert "PIP_INDEX_URL" not in environment
    assert environment["PIP_CONFIG_FILE"] == os.devnull
    assert os.environ["UV_INDEX"] == "https://private.example/simple"


def test_finds_packages_whose_requires_python_excludes_a_supported_version(
    monkeypatch, tmp_path
):
    for name, requires_python in [
        ("Capped_Package", ">=3.10,<3.13"),
        ("uncapped", ">=3.10"),
        ("unconstrained", None),
    ]:
        info = tmp_path / f"{name}-1.0.dist-info"
        info.mkdir()
        metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n"
        if requires_python:
            metadata += f"Requires-Python: {requires_python}\n"
        (info / "METADATA").write_text(metadata)
    monkeypatch.setattr(
        "subprocess.run", Mock(return_value=Mock(stdout=f"{tmp_path}\n"))
    )

    gaps = check_install.unsupported_pythons(tmp_path / "python")

    supported = check_install.python_versions(">=3.12,<3.15")
    assert gaps == {
        "capped-package==1.0": [version for version in supported if version >= "3.13"]
    }


def test_python_support_gaps_fail_unless_an_exception_matches(monkeypatch):
    monkeypatch.setattr(
        check_install, "REQUIRES_PYTHON_EXCEPTIONS", {"capped==1.0": "https://fix"}
    )
    check_install.check_python_support({"capped==1.0": ["3.13"]})
    with pytest.raises(AssertionError, match="other==2.0"):
        check_install.check_python_support(
            {"capped==1.0": ["3.13"], "other==2.0": ["3.14"]}
        )
    with pytest.raises(AssertionError, match="Remove"):
        check_install.check_python_support({})
