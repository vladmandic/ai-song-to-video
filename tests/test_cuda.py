"""Unit tests for app/cuda.py: ptxas resolution + the eager-mode switch."""

# pylint: disable=redefined-outer-name,protected-access,unused-argument

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from app import cuda as cuda_tools


def _fake_ptxas(root: Path) -> Path:
    """An executable named ptxas inside root/bin (the toolkit layout)."""
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    ptxas = bin_dir / "ptxas"
    ptxas.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ptxas.chmod(ptxas.stat().st_mode | stat.S_IXUSR)
    return ptxas


@pytest.fixture
def scrubbed_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A toolkit-free environment: no PATH ptxas, no CUDA_* pointing anywhere."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    for name in ("CUDA_HOME", "CUDA_PATH", "CUDA_TOOLKIT_ROOT_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cuda_tools, "_CUDA_ROOTS", ())
    cuda_tools._PREPARED.clear()
    return tmp_path


def test_find_ptxas_uses_the_environment(scrubbed_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ptxas = _fake_ptxas(scrubbed_env / "toolkit")
    monkeypatch.setenv("CUDA_HOME", str(scrubbed_env / "toolkit"))
    assert cuda_tools.find_ptxas() == ptxas


def test_find_ptxas_none_without_a_toolkit(scrubbed_env: Path) -> None:
    assert cuda_tools.find_ptxas() is None


def test_prepare_warns_and_leaves_the_environment_alone(scrubbed_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path_before = os.environ["PATH"]
    assert cuda_tools.prepare("asr") is None
    # nothing invented: the environment stays as it was
    assert os.environ["PATH"] == path_before
    assert "CUDA_HOME" not in os.environ


def test_prepare_exports_the_toolkit(scrubbed_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A bogus CUDA_HOME must not hide the toolkit that IS installed."""
    root = scrubbed_env / "usr-local"
    ptxas = _fake_ptxas(root / "cuda")
    monkeypatch.setattr(cuda_tools, "_CUDA_ROOTS", (str(root / "cuda"),))
    monkeypatch.setenv("CUDA_HOME", "/nonexistent/cuda")
    assert cuda_tools.find_ptxas() == ptxas
    assert cuda_tools.prepare("asr") == ptxas
    assert os.environ["CUDA_HOME"] == str(root / "cuda")
    assert os.environ["CUDA_PATH"] == str(root / "cuda")
    # the toolkit's bin leads PATH, which is what the JIT lookups read
    assert os.environ["PATH"].split(os.pathsep)[0] == str(root / "cuda" / "bin")


def test_prepare_is_idempotent_per_tool(scrubbed_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_ptxas(scrubbed_env / "toolkit")
    cuda_tools.prepare("asr")
    prepared = set(cuda_tools._PREPARED)
    cuda_tools.prepare("asr")  # already prepared: no second resolution
    assert prepared == cuda_tools._PREPARED


def test_force_eager_disables_dynamo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TORCHDYNAMO_DISABLE", raising=False)
    cuda_tools.force_eager()
    assert os.environ["TORCHDYNAMO_DISABLE"] == "1"
    import torch._dynamo  # pylint: disable=import-outside-toplevel

    assert torch._dynamo.config.disable is True
