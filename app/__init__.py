"""socials - episodic music video generator app package.

The `socials` script entrypoint is `app.cli:main`; see docs/PLAN-1.md.
"""

from typing import Any


def __getattr__(name: str) -> Any:
    """Lazily expose app.cli.main so `python -m app.cli` avoids the runpy warning."""
    if name == "main":
        from app.cli import main

        return main
    msg = f"module 'app' has no attribute '{name}'"
    raise AttributeError(msg)


# 'main' is lazily exposed via __getattr__ above
# pylint: disable-next=undefined-all-variable
__all__ = ["main"]
