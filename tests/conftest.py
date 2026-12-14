"""Pytest settings. Browser tests (test_*_browser.py) are marked ``browser`` (NFR-9.2), so ``pytest -m "not browser"``
runs everything else when Chromium isn't installed; ``playwright install chromium`` installs it."""

from __future__ import annotations

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.nodeid.split("::")[0].endswith("_browser.py"):
            item.add_marker(pytest.mark.browser)
