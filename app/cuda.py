"""GPU toolchain helpers for the local-GPU workflows (asr now, dlss later).

The models in these workflows compile device code through torch/triton and
cuDNN's JIT engines, and every one of those paths shells out to ``ptxas``.
When the process environment does not resolve it - a stripped ``PATH``, a
``CUDA_HOME`` pointing at a toolkit that is not there - the model dies in the
middle of inference with a bare "Cannot find ptxas" instead of a usable
message. These helpers resolve the toolkit once per process, export it into
the environment where every JIT lookup can see it, and can force the whole
stack off ``torch.compile``: an asr run happens once per season and has no
reason to pay for compilation.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from app.logger import log

# toolkit roots probed when the environment does not name one
_CUDA_ROOTS = ("/usr/local/cuda", "/usr/local/cuda-13", "/usr/local/cuda-12")
# ptxas lives in bin/ in a toolkit install and in bin64/ in some layouts
_PTXAS_SUBDIRS = ("bin", "bin64")
# tools whose environment has already been prepared (log/respect once each)
_PREPARED: set[str] = set()


def _ptxas_in(root: Path) -> Path | None:
    """The ptxas executable inside a toolkit root, when it is executable."""
    for sub in _PTXAS_SUBDIRS:
        candidate = root / sub / "ptxas"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_ptxas() -> Path | None:
    """Locate a ptxas executable: PATH first, then the usual toolkit roots.

    Returns None when no candidate works, so the caller can say so instead of
    letting a JIT step fail with the tool's own error text.
    """
    found = shutil.which("ptxas")
    if found:
        return Path(found)
    for name in ("CUDA_HOME", "CUDA_PATH", "CUDA_ROOT", "CUDA_TOOLKIT_ROOT_DIR"):
        value = os.environ.get(name, "")
        if value:
            ptxas = _ptxas_in(Path(value))
            if ptxas is not None:
                return ptxas
    for root in _CUDA_ROOTS:
        base = Path(root)
        if not base.is_dir():
            continue
        ptxas = _ptxas_in(base)
        if ptxas is not None:
            return ptxas
        # a versioned install (cuda-13.4) next to the unversioned symlink
        for sibling in sorted(base.parent.glob("cuda-*")):
            candidate = _ptxas_in(sibling)
            if candidate is not None:
                return candidate
    return None


def prepare(tool: str = "") -> Path | None:
    """Point the process environment at a resolvable CUDA toolkit.

    Exports ``CUDA_HOME``/``CUDA_PATH`` and puts the toolkit's ``bin`` at the
    front of ``PATH``, which is what torch, triton and cuDNN actually look at
    when they JIT device code. Idempotent per *tool*: the resolution is logged
    once, and an environment that already resolves ptxas is left untouched.
    Returns the ptxas that was found, or None (logged as a warning).
    """
    if tool in _PREPARED:
        return find_ptxas()
    _PREPARED.add(tool)
    ptxas = find_ptxas()
    if ptxas is None:
        log.warning(
            "no ptxas found on PATH or in %s; cuda JIT steps of this workflow may fail until the cuda toolkit is installed or CUDA_HOME is set",
            ", ".join(_CUDA_ROOTS),
        )
        return None
    toolkit = ptxas.parent.parent
    if os.environ.get("CUDA_HOME") != str(toolkit):
        os.environ["CUDA_HOME"] = str(toolkit)
        os.environ["CUDA_PATH"] = str(toolkit)
    bin_dir = str(ptxas.parent)
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    # the toolkit belongs FIRST: a stale ptxas further along PATH is the usual
    # reason a JIT step picks up the wrong toolchain (or none at all)
    if not path_entries or path_entries[0] != bin_dir:
        os.environ["PATH"] = os.pathsep.join([bin_dir, os.environ.get("PATH", "")])
    log.info("cuda toolchain for %s: ptxas=%s CUDA_HOME=%s", tool or "gpu", ptxas, toolkit)
    return ptxas


def force_eager() -> None:
    """Keep torch.compile out of the current process.

    These workflows run once per season: dynamo/inductor buys nothing over a
    handful of minutes of inference and costs both the cold compile and every
    ptxas invocation it implies. Setting the flag after torch is already
    imported (a long-lived server) is what actually takes effect; the
    environment variable covers processes that import torch later.
    """
    os.environ["TORCHDYNAMO_DISABLE"] = "1"
    try:
        import torch._dynamo  # pylint: disable=import-outside-toplevel

        # dynamo's config has no public accessor for this switch
        # pylint: disable-next=protected-access
        torch._dynamo.config.disable = True
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.warning("torch._dynamo could not be disabled (%s); continuing in eager anyway", exc)
