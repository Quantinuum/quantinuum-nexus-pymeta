"""Build both distributions and pylock.toml, and install each in isolated environments."""

import argparse
import importlib.metadata
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from python_matrix import python_versions

ROOT = Path(__file__).resolve().parents[1]
# These checks resolve packages afresh rather than from uv.lock, so they enforce
# the repository's PyPI-only configuration however the script is launched.
# Keep in sync with the unexported variables in the justfile.
SOURCE_VARIABLES = (
    "UV_ENV_FILE",
    "UV_NO_CONFIG",
    "UV_INDEX",
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "UV_FIND_LINKS",
    "UV_NO_INDEX",
    "UV_INDEX_STRATEGY",
    "UV_PUBLISH_URL",
    "UV_PUBLISH_INDEX",
)
# Installed packages whose Requires-Python excludes a supported Python version,
# as exact name==version pins with the upstream fix. pip refuses to install them
# on the excluded versions; uv ignores Requires-Python upper bounds and installs
# them anyway. Remove an entry once the pin moves to a fixed version.
REQUIRES_PYTHON_EXCEPTIONS = {
    "quantinuum-qircheck==0.9.0": (
        "https://github.com/Quantinuum/quantinuum-qircheck/pull/51"
    ),
}


def check_installed() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    distribution = importlib.metadata.distribution(project["name"])
    assert distribution.version == project["version"]
    assert set(distribution.metadata["Requires-Python"].split(",")) == set(
        project["requires-python"].split(",")
    )
    expected = {requirement.lower() for requirement in project["dependencies"]}
    actual = {requirement.lower() for requirement in distribution.requires or []}
    assert actual == expected, (actual, expected)
    for requirement in project["dependencies"]:
        name, version = requirement.split("==")
        assert "*" not in version, requirement
        installed = importlib.metadata.version(name)
        assert installed == version, (name, installed, version)
    print(f"Verified {project['name']}=={distribution.version} on {sys.version}")


def unsupported_pythons(python: Path) -> dict[str, list[str]]:
    """Map name==version of each package installed for an environment's Python to
    the supported Python versions excluded by its Requires-Python."""
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    supported = python_versions(project["requires-python"])
    site_packages = subprocess.run(
        [
            str(python),
            "-c",
            "import sysconfig; print(sysconfig.get_path('purelib'))",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    gaps = {}
    for distribution in importlib.metadata.distributions(path=[site_packages]):
        specifier = SpecifierSet(distribution.metadata.get("Requires-Python", ""))
        excluded = [version for version in supported if f"{version}.0" not in specifier]
        if excluded:
            name = canonicalize_name(distribution.metadata["Name"])
            gaps[f"{name}=={distribution.version}"] = excluded
    return gaps


def run(*command: str) -> None:
    # Also make pip ignore configuration files and PIP_* index overrides.
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in SOURCE_VARIABLES and not name.startswith("PIP_")
    }
    environment["UV_CONFIG_FILE"] = str(ROOT / "uv.toml")
    environment["PIP_CONFIG_FILE"] = os.devnull
    subprocess.run(command, cwd=ROOT, env=environment, check=True)


def check_distributions() -> None:
    run("uv", "build", "--clear")
    dist = ROOT / "dist"
    wheels, sources = sorted(dist.glob("*.whl")), sorted(dist.glob("*.tar.gz"))
    assert len(wheels) == 1 and len(sources) == 1, (wheels, sources)
    lock = dist / "pylock.toml"
    # Keep in sync with the release asset export in publish.yml.
    run(
        "uv",
        "export",
        "--locked",
        "--format",
        "pylock.toml",
        "--no-header",
        "--no-default-groups",
        "--no-emit-project",
        "-o",
        str(lock),
    )
    installations = [
        [[str(wheels[0])]],
        [[str(sources[0])]],
        # pylock.toml cannot be combined with other requirements in one command.
        [["-r", str(lock)], ["--no-deps", str(wheels[0])]],
    ]
    gaps = {}
    for steps in installations:
        with tempfile.TemporaryDirectory(prefix="nexus-install-") as temporary:
            python = create_environment(Path(temporary))
            for arguments in steps:
                run("uv", "pip", "install", "--python", str(python), *arguments)
            run("uv", "pip", "check", "--python", str(python))
            run(str(python), str(Path(__file__).resolve()), "--check")
            gaps |= unsupported_pythons(python)
    check_python_support(gaps)
    current = f"{sys.version_info.major}.{sys.version_info.minor}"
    blocked = [pin for pin, excluded in gaps.items() if current in excluded]
    if blocked:
        print(f"Skipping the pip installation on Python {current}: {blocked}")
        return
    # pip, unlike uv, enforces upper bounds on dependencies' Requires-Python.
    with tempfile.TemporaryDirectory(prefix="nexus-install-") as temporary:
        python = create_environment(Path(temporary), "--seed")
        pip = [str(python), "-m", "pip", "--disable-pip-version-check"]
        run(*pip, "install", "--progress-bar", "off", str(wheels[0]))
        run(*pip, "check")
        run(str(python), str(Path(__file__).resolve()), "--check")


def create_environment(directory: Path, *options: str) -> Path:
    environment = directory / "venv"
    run("uv", "venv", "--python", sys.executable, *options, str(environment))
    return environment / (
        "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    )


def check_python_support(gaps: dict[str, list[str]]) -> None:
    unexpected = {
        pin: excluded
        for pin, excluded in gaps.items()
        if pin not in REQUIRES_PYTHON_EXCEPTIONS
    }
    assert not unexpected, (
        "These packages' Requires-Python excludes supported Python versions, so "
        f"pip cannot install the SDK there: {unexpected}"
    )
    stale = set(REQUIRES_PYTHON_EXCEPTIONS) - set(gaps)
    assert not stale, f"Remove these resolved REQUIRES_PYTHON_EXCEPTIONS: {stale}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    if parser.parse_args().check:
        check_installed()
    else:
        check_distributions()
