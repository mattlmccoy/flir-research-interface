"""Verification gate for the bootstrap ``install.sh`` (shell, so not unit-testable in Python — we
drive it through bash). Guards the two bugs that made a Linux ``curl | bash`` do nothing: the
silent ``$0``/sed self-dispatch, and the Debian-only package logic that skipped Fedora.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "install.sh"
UNINSTALL_SH = REPO_ROOT / "uninstall.sh"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")


def _detect_with(stub_managers: list[str], tmp_path: Path) -> str:
    """Source install.sh (FRI_INSTALL_LIB=1, so main() does not run) with a PATH that contains
    only the given stub package managers, then echo detect_pkg_mgr's answer."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir(parents=True)
    for name in stub_managers:
        p = stub_dir / name
        p.write_text("#!/usr/bin/env bash\nexit 0\n")
        os.chmod(p, 0o755)
    script = f'FRI_INSTALL_LIB=1 source "{INSTALL_SH}"\ndetect_pkg_mgr\n'
    out = subprocess.run(
        [BASH, "-c", script],
        env={"PATH": str(stub_dir), "FRI_INSTALL_LIB": "1", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_detect_pkg_mgr_picks_the_distro_package_manager(tmp_path: Path) -> None:
    assert _detect_with(["dnf"], tmp_path / "fedora") == "dnf"  # Fedora — the reported failure
    assert _detect_with(["apt-get"], tmp_path / "ubuntu") == "apt-get"
    assert _detect_with(["pacman"], tmp_path / "arch") == "pacman"
    assert _detect_with(["zypper"], tmp_path / "suse") == "zypper"
    assert _detect_with([], tmp_path / "bare") == "none"


def test_apt_preferred_when_multiple_present(tmp_path: Path) -> None:
    # A box with both apt and dnf resolves deterministically (apt first), never ambiguous.
    assert _detect_with(["apt-get", "dnf"], tmp_path) == "apt-get"


def test_no_broken_self_dispatch_and_is_sourceable(tmp_path: Path) -> None:
    text = INSTALL_SH.read_text()
    # The old bug: `exec bash -c "$(sed -n ... "$0")"` — empty under curl|bash, silent no-op.
    assert 'sed -n' not in text, "install.sh must not self-parse via sed $0 (broke curl|bash)"
    assert 'exec bash -c' not in text
    # Sourcing as a library must define functions without executing main().
    marker = tmp_path / "ran"
    script = (
        f'FRI_INSTALL_LIB=1 source "{INSTALL_SH}"\n'
        f'type detect_pkg_mgr linux_main mac_main main >/dev/null\n'
        f'echo sourced-ok\n'
    )
    out = subprocess.run(
        [BASH, "-c", script],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "sourced-ok" in out.stdout
    assert not marker.exists()


def test_install_defines_the_pyspin_and_updater_helpers() -> None:
    # Linux camera-driver install (extract .deb libs + wheel) and the persistent re-run command.
    script = (
        f'FRI_INSTALL_LIB=1 source "{INSTALL_SH}"\n'
        f'type _extract_spinnaker_libs_from_deb _install_pyspin_wheel install_updater '
        f'print_persistent_commands >/dev/null\n'
        f'echo ok\n'
    )
    out = subprocess.run(
        [BASH, "-c", script],
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "ok" in out.stdout


def test_uninstall_is_sourceable_and_does_nothing_on_import(tmp_path: Path) -> None:
    # Sourcing the uninstaller as a library must NOT remove services or files.
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    sentinel = home / ".local" / "bin" / "fri-update"
    sentinel.write_text("#!/usr/bin/env bash\n")
    script = (
        f'FRI_UNINSTALL_LIB=1 source "{UNINSTALL_SH}"\n'
        f'type uninstall_main remove_service_linux remove_service_macos remove_updater >/dev/null\n'
        f'echo ok\n'
    )
    out = subprocess.run(
        [BASH, "-c", script],
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "ok" in out.stdout
    assert sentinel.exists(), "sourcing uninstall.sh must not delete anything"


def _sdk_get(
    home: Path, name: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    out = home / "out.bin"
    script = f'FRI_INSTALL_LIB=1 source "{INSTALL_SH}"\nsdk_get "{name}" "{out}"\n'
    env = {"PATH": os.environ["PATH"], "FRI_INSTALL_LIB": "1", "HOME": str(home)}
    env.update(extra_env or {})
    return subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True)


def test_sdk_files_come_from_the_lab_dropbox_not_a_public_url(tmp_path: Path) -> None:
    """Teledyne's SDK can't be redistributed: the installer copies it from the lab Dropbox."""
    name = "spinnaker_python-4.4.0.246-cp312-cp312-macosx_14_0_arm64.tar.gz"
    folder = tmp_path / "GaTech Dropbox" / "Me" / "lab" / "research" / "binderjet" / "code"
    folder = folder / "sdk-4.4.0.246"
    folder.mkdir(parents=True)
    (folder / name).write_bytes(b"sdk")
    r = _sdk_get(tmp_path, name)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.bin").read_bytes() == b"sdk"
    assert 'SDK_BASE="${FRI_SDK_BASE_URL:-}"' in INSTALL_SH.read_text()  # no default public URL


def test_sdk_missing_everywhere_fails_without_downloading(tmp_path: Path) -> None:
    r = _sdk_get(tmp_path, "SpinnakerSDK_FULL_4.4.0.246_x64.exe")
    assert r.returncode != 0
    assert not (tmp_path / "out.bin").exists()


def test_fri_sdk_dir_wins(tmp_path: Path) -> None:
    d = tmp_path / "sdk"
    d.mkdir()
    (d / "x.tar.gz").write_bytes(b"from-dir")
    r = _sdk_get(tmp_path, "x.tar.gz", {"FRI_SDK_DIR": str(d)})
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.bin").read_bytes() == b"from-dir"
