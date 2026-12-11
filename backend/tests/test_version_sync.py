"""One version: rfam-release publishes __init__.__version__, uv and pip read pyproject.toml."""

from pathlib import Path

import tomllib

import flir_research_interface


def test_package_version_matches_pyproject() -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    released = tomllib.loads(pyproject.read_text())["project"]["version"]
    assert flir_research_interface.__version__ == released
