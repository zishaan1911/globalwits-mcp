"""Shared test setup."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_ai(monkeypatch):
    """Tests never call a real AI: the Antigravity CLI is off unless a test turns it on with a fake."""
    monkeypatch.setenv("GLOBALWITS_USE_AGY", "false")
    monkeypatch.setenv("GLOBALWITS_REVIEW_EMAILS", "false")  # tests that need it turn it on
