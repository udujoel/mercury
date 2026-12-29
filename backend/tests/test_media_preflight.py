"""Production's media setup must stop before paid calls if decoding can't work."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "briefing.yml"
INSTALLER = ROOT / "scripts" / "install-ffmpeg.sh"


def _executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


def _install(
    tmp_path: Path,
    *,
    preinstalled: dict[str, int],
    download_exit: int,
    install_exit: int = 0,
    installed: tuple[str, ...] = ("ffmpeg", "ffprobe"),
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Exercise the actual shell installer with an isolated PATH, never apt."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, code in preinstalled.items():
        _executable(bin_dir / name, f"exit {code}")

    staging = tmp_path / "staging"
    staging.mkdir()
    for binary in installed:
        _executable(staging / binary, "exit 0")
    calls = tmp_path / "calls"
    calls.touch()
    # sudo itself is the stub. Neither the package manager nor timeout can
    # reach the network. Copy pre-staged fake binaries only on the unpack.
    _executable(
        bin_dir / "sudo",
        f"""printf '%s\\n' "$1" >> "$CALLS"
if [[ "$1" == timeout ]]; then
  [[ "$*" == *"--reinstall --download-only ffmpeg"* ]] || exit 98
  exit {download_exit}
fi
if [[ "$1" != apt-get ]]; then exit 99; fi
[[ "$*" == *"--reinstall --no-download ffmpeg"* ]] || exit 98
if [[ {install_exit} != 0 ]]; then exit {install_exit}; fi
for binary in "$STAGING"/*; do
  /bin/cp "$binary" "$BIN/"
done
exit 0""",
    )
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, str(INSTALLER)],
        text=True,
        capture_output=True,
        timeout=5,
        env={
            "PATH": str(bin_dir),
            "BIN": str(bin_dir),
            "STAGING": str(staging),
            "CALLS": str(calls),
        },
    )
    return result, calls.read_text().splitlines()


def test_preinstalled_working_pair_skips_apt(tmp_path):
    result, calls = _install(
        tmp_path,
        preinstalled={"ffmpeg": 0, "ffprobe": 0},
        download_exit=1,
    )

    assert result.returncode == 0, result.stdout
    assert calls == []


def test_missing_probe_exhausts_three_downloads_and_fails(tmp_path):
    result, calls = _install(tmp_path, preinstalled={"ffmpeg": 0}, download_exit=124)

    assert result.returncode != 0
    assert calls == ["timeout", "timeout", "timeout"]
    assert "::error::ffprobe" in result.stdout
    assert "stopping before briefing generation" in result.stdout


def test_successful_install_requires_both_binaries(tmp_path):
    result, calls = _install(tmp_path, preinstalled={}, download_exit=0)

    assert result.returncode == 0, result.stdout
    assert calls == ["timeout", "apt-get"]


@pytest.mark.parametrize("missing", ["ffmpeg", "ffprobe"])
def test_even_successful_apt_fails_if_one_binary_is_missing(tmp_path, missing):
    other = "ffmpeg" if missing == "ffprobe" else "ffprobe"
    result, calls = _install(
        tmp_path, preinstalled={}, download_exit=0, installed=(other,)
    )

    assert result.returncode != 0
    assert calls == ["timeout", "apt-get"]
    assert f"::error::{missing}" in result.stdout


def test_broken_preinstalled_binary_is_not_accepted(tmp_path):
    result, calls = _install(
        tmp_path, preinstalled={"ffmpeg": 0, "ffprobe": 1}, download_exit=124
    )

    assert result.returncode != 0
    assert calls == ["timeout", "timeout", "timeout"]
    assert "::error::ffprobe" in result.stdout


@pytest.mark.parametrize("preinstalled", [{"ffmpeg": 1, "ffprobe": 0}, {"ffprobe": 0}])
def test_repair_reinstalls_broken_or_missing_binary(tmp_path, preinstalled):
    result, calls = _install(tmp_path, preinstalled=preinstalled, download_exit=0)

    assert result.returncode == 0, result.stdout
    assert calls == ["timeout", "apt-get"]


def test_failed_unpack_does_not_retry_or_continue(tmp_path):
    result, calls = _install(tmp_path, preinstalled={}, download_exit=0, install_exit=1)

    assert result.returncode != 0
    assert calls == ["timeout", "apt-get"]
    assert "stopping before briefing generation" in result.stdout


def test_workflow_calls_installer_before_paid_generation_and_fails_closed():
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["generate"]["steps"]
    install = next(
        step for step in steps if step.get("run") == "../scripts/install-ffmpeg.sh"
    )
    generate = next(step for step in steps if step.get("name") == "Generate")

    # The shell entrypoint is exercised above. GitHub's default is to halt
    # following steps on failure; the Dec 28 job explicitly disabled it.
    assert steps.index(install) < steps.index(generate)
    assert "continue-on-error" not in install
    assert "if" not in install
    assert "if" not in generate
