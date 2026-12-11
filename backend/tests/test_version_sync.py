"""One version: rfam-release publishes __init__.__version__, uv and pip read pyproject.toml."""

import tomllib
from pathlib import Path

import flir_research_interface


def test_package_version_matches_pyproject() -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    released = tomllib.loads(pyproject.read_text())["project"]["version"]
    assert flir_research_interface.__version__ == released
