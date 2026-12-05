# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Shared test settings: no test reaches the network or the model (CI has neither)."""

import pytest


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    """A page written in a test isn't tried in a real browser (slow, and CI has none): tests that need the try
    give their own."""
    from harness.tools import browser
    monkeypatch.setattr(browser, "available", lambda: False)
