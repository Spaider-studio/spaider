"""What is installed is what was tested: every way to install the server goes through uv.lock.

Up to 0.6 none did. The images, the setup without Docker and CI each took whatever was newest that day.
"""
from __future__ import annotations

import importlib.metadata
import os
import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
PROJECT = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]
LOCKED: dict[str, set[str]] = {}
for _package in tomllib.loads((BACKEND / "uv.lock").read_text())["package"]:
    LOCKED.setdefault(_package["name"], set()).add(_package.get("version", ""))


def test_the_lock_fits_what_the_project_asks_for():
    asked = [*PROJECT["dependencies"], *(item for extra in PROJECT["optional-dependencies"].values() for item in extra)]
    for requirement in map(Requirement, asked):
        versions = LOCKED[canonicalize_name(requirement.name)]
        assert all(requirement.specifier.contains(version) for version in versions), (str(requirement), versions)
    assert LOCKED["spaider-backend"] == {PROJECT["version"]}


@pytest.mark.parametrize("name", ["Dockerfile", "Dockerfile.worker"])
def test_the_images_install_the_lock_and_nothing_else(name):
    commands = [line for line in (BACKEND / name).read_text().splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(commands)
    assert "uv export --quiet --frozen --no-dev" in text and "--require-hashes" in text
    assert "--no-deps ." in text
    # A second index can offer a package of the same name.
    assert "index" not in text and "[dev]" not in text and "--extra" not in text


def test_the_package_and_the_ci_install_the_lock():
    workflows = ROOT / ".github" / "workflows"
    if not workflows.is_dir():
        pytest.fail("this test needs the whole repository")
    release, ci = (workflows / "containers-release.yml").read_text(), (workflows / "ci.yml").read_text()
    assert release.index("scripts/export_lock.py") < release.index("build --wheel backend")
    assert "locked.txt" in (BACKEND / "pyproject.toml").read_text()
    loose = [line for line in ci.splitlines() if re.search(r"pip install.*(backend|\.\[dev\])", line) and "--no-deps" not in line]
    assert loose == [] and ci.count("uv sync --locked --extra dev") == 2


@pytest.mark.skipif(not os.environ.get("CI"), reason="a workstation may have other versions, CI may not")
def test_these_tests_run_with_the_locked_versions():
    wrong = {
        name: importlib.metadata.version(name)
        for name in map(lambda item: canonicalize_name(Requirement(item).name), PROJECT["dependencies"])
        if importlib.metadata.version(name) not in LOCKED[name]
    }
    assert wrong == {}
