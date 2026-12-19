"""Smoke tests for the app package wiring."""

import app


def test_app_has_entrypoint() -> None:
    assert callable(app.main)


def test_app_imports_clean() -> None:
    assert app.__doc__ is not None
