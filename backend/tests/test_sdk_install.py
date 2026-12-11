"""Tests for the Spinnaker/PySpin artifact selector (platform -> which file to install)."""

from __future__ import annotations

import os

import pytest

from flir_research_interface.sdk_install import (
    SPINNAKER_VERSION,
    Selection,
    _lazy_dlopen_flags,
    select_artifacts,
)


def test_lazy_dlopen_flags_swaps_now_for_lazy() -> None:
    # PySpin links libSpinVideo (ffmpeg) but we never call it; importing lazily keeps a hardened
    # loader from having to resolve that unused, ffmpeg-version-sensitive path at load time.
    now = getattr(os, "RTLD_NOW", 0)
    lazy = getattr(os, "RTLD_LAZY", 0)
    glob = getattr(os, "RTLD_GLOBAL", 0)
    out = _lazy_dlopen_flags(now | glob)
    assert out & lazy  # lazy binding requested
    assert not (out & now)  # eager binding cleared
    assert out & glob  # unrelated flags preserved


def test_macos_apple_silicon_py312_points_at_bundled_wheel_tarball() -> None:
    sel = select_artifacts(system="Darwin", machine="arm64", python=(3, 12))
    assert isinstance(sel, Selection)
    assert sel.supported is True
    assert sel.sdk_artifact_hint.startswith("Spinnaker") and "macOS" in sel.sdk_artifact_hint
    assert (
        sel.pyspin_glob == f"spinnaker_python-{SPINNAKER_VERSION}-cp312-cp312-macosx_*_arm64.tar.gz"
    )
    assert "/Applications/Spinnaker/PySpin" in sel.pyspin_search_dirs
    assert any("ffmpeg@6" in step for step in sel.steps)


def test_macos_intel_is_not_supported_by_spinnaker_4() -> None:
    sel = select_artifacts(system="Darwin", machine="x86_64", python=(3, 12))
    assert sel.supported is False
    assert "3.2" in sel.reason  # Teledyne: Intel Macs must use Spinnaker 3.2


def test_linux_jammy_amd64_py310() -> None:
    sel = select_artifacts(system="Linux", machine="x86_64", python=(3, 10), linux_codename="jammy")
    assert sel.supported is True
    assert sel.sdk_glob == f"spinnaker-{SPINNAKER_VERSION}-jammy-amd64-pkg.tar.gz"
    assert (
        sel.pyspin_glob == f"spinnaker_python-{SPINNAKER_VERSION}-cp310-cp310-linux_x86_64.tar.gz"
    )


def test_linux_arm64_maps_machine_names() -> None:
    sel = select_artifacts(
        system="Linux", machine="aarch64", python=(3, 12), linux_codename="noble"
    )
    assert sel.sdk_glob == f"spinnaker-{SPINNAKER_VERSION}-noble-arm64-pkg.tar.gz"
    assert (
        sel.pyspin_glob == f"spinnaker_python-{SPINNAKER_VERSION}-cp312-cp312-linux_aarch64.tar.gz"
    )


def test_windows_x64() -> None:
    sel = select_artifacts(system="Windows", machine="AMD64", python=(3, 11))
    assert sel.supported is True
    assert sel.sdk_glob == f"SpinnakerSDK_FULL_{SPINNAKER_VERSION}_x64.exe"
    assert sel.pyspin_glob == f"spinnaker_python-{SPINNAKER_VERSION}-cp311-cp311-win_amd64.*"


@pytest.mark.parametrize("python", [(3, 9), (3, 13), (3, 14)])
def test_unsupported_python_versions_are_refused(python: tuple[int, int]) -> None:
    sel = select_artifacts(system="Darwin", machine="arm64", python=python)
    assert sel.supported is False
    assert "3.10" in sel.reason and "3.12" in sel.reason


def test_local_match_is_reported_when_a_file_matches_the_glob() -> None:
    sel = select_artifacts(
        system="Linux",
        machine="aarch64",
        python=(3, 12),
        linux_codename="focal",
        local_files=[
            "vendor/spinnaker/spinnaker-4.4.0.246-focal-arm64-pkg.tar.gz",
            "vendor/spinnaker/spinnaker_python-4.4.0.246-cp312-cp312-linux_aarch64.tar.gz",
            "vendor/spinnaker/SpinnakerSDK_FULL_4.4.0.246_x64.exe",
        ],
    )
    assert sel.sdk_local == "vendor/spinnaker/spinnaker-4.4.0.246-focal-arm64-pkg.tar.gz"
    assert (
        sel.pyspin_local
        == "vendor/spinnaker/spinnaker_python-4.4.0.246-cp312-cp312-linux_aarch64.tar.gz"
    )


def test_no_local_match_yields_none_and_download_instruction() -> None:
    sel = select_artifacts(system="Windows", machine="AMD64", python=(3, 12), local_files=[])
    assert sel.sdk_local is None and sel.pyspin_local is None
    assert any("teledynevisionsolutions.com" in step for step in sel.steps)


# --- PySpin missing in the Python that runs this server (RFAM Suite or a fresh venv) ---
from flir_research_interface.sdk_install import detect_and_select, pyspin_fix  # noqa: E402

SUITE_PY = (
    "C:/Users/m/AppData/Roaming/RFAM Suite/tools/flir/versions/0.4.72/backend/.venv/"
    "Scripts/python.exe"
)
WIN_WHL = "spinnaker_python-4.4.0.246-cp312-cp312-win_amd64.whl"
MAC_TGZ = "spinnaker_python-4.4.0.246-cp312-cp312-macosx_14_0_arm64.tar.gz"


def test_a_wheel_in_a_downloads_subfolder_is_found(tmp_path, monkeypatch) -> None:
    """Teledyne's zip unpacks to Downloads/<name>/<name>.whl: look two folders deep."""
    import platform as _pf

    monkeypatch.setattr(_pf, "system", lambda: "Windows")
    monkeypatch.setattr(_pf, "machine", lambda: "AMD64")
    name = f"spinnaker_python-{SPINNAKER_VERSION}-cp312-cp312-win_amd64"
    (tmp_path / "Downloads" / name).mkdir(parents=True)
    (tmp_path / "Downloads" / name / f"{name}.whl").write_bytes(b"x")
    sel = detect_and_select(
        vendor_dir=str(tmp_path / "nowhere"), home=str(tmp_path), python=(3, 12)
    )
    assert sel.pyspin_local and sel.pyspin_local.endswith(f"{name}.whl")
    assert str(tmp_path / "Downloads") in sel.pyspin_search_dirs


def test_fix_under_rfam_suite_points_at_the_suite_setting() -> None:
    fix = pyspin_fix(found=f"C:/Users/m/Downloads/x/{WIN_WHL}", python_exe=SUITE_PY, environ={})
    assert fix["in_suite"] is True
    assert "RFAM Suite → Settings → FLIR studio → PySpin wheel" in fix["text"]
    assert WIN_WHL in fix["text"]


def test_fix_standalone_gives_the_exact_install_command_for_this_python() -> None:
    py = "/Users/m/flir/backend/.venv/bin/python"
    fix = pyspin_fix(found="/Users/m/Downloads/w.whl", python_exe=py, environ={})
    assert fix["in_suite"] is False
    assert fix["command"] == f'uv pip install --python "{py}" "/Users/m/Downloads/w.whl"'


def test_fix_without_a_wheel_says_where_to_get_it_and_that_it_is_not_the_sdk() -> None:
    fix = pyspin_fix(found=None, python_exe="/x/RFAM Suite/tools/flir/bin/python", environ={})
    assert "separate download" in fix["text"] and "cp312" in fix["text"]
    assert pyspin_fix(found=None, python_exe="/x/py", environ={"RFAM_SUITE": "1"})["in_suite"]


def test_an_archive_standalone_says_unpack_and_choose_the_wheel() -> None:
    """macOS ships the wheel inside a .tar.gz, Windows as a .zip download."""
    for found in (f"/Applications/Spinnaker/PySpin/{MAC_TGZ}", "C:/Users/m/Downloads/w.zip"):
        fix = pyspin_fix(found=found, python_exe="/x/py", environ={})
        assert "unpack it" in fix["text"] and "choose the .whl inside" in fix["text"]
        assert fix["command"] is None  # uv cannot install an archive directly


def test_an_archive_under_the_suite_can_be_chosen_as_is() -> None:
    """RFAM Suite 0.1.21+ unpacks the .zip/.tar.gz itself."""
    found = f"/Applications/Spinnaker/PySpin/{MAC_TGZ}"
    fix = pyspin_fix(found=found, python_exe=SUITE_PY, environ={})
    assert MAC_TGZ in fix["text"] and ".zip/.tar.gz" in fix["text"]
    assert fix["command"] is None
