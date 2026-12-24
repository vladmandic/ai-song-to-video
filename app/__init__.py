"""socials - episodic music video generator app package.

The `socials` script entrypoint is `app.cli:main`; see docs/PLAN-1.md.
"""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import Any

APP_NAME = "socials"

try:  # installed package (uv sync): metadata is authoritative
    __version__ = _pkg_version(APP_NAME)
except PackageNotFoundError:  # running from a source checkout without install
    __version__ = "0.0.0"


def __getattr__(name: str) -> Any:
    """Lazily expose app.cli.main so `python -m app.cli` avoids the runpy warning."""
    if name == "main":
        from app.cli import main

        return main
    msg = f"module 'app' has no attribute '{name}'"
    raise AttributeError(msg)


# 'main' is lazily exposed via __getattr__ above
# pylint: disable-next=undefined-all-variable
__all__ = ["APP_NAME", "__version__", "main"]
