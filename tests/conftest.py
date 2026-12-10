"""Make the repository importable and stub the FRITZ!Box client."""

from __future__ import annotations

from pathlib import Path
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def mock_fritz():
    """Avoid TR-064 during config-flow and entry setup."""
    with (
        patch(
            "custom_components.anwesenheit_nachtrag.config_flow.verify_login",
            return_value=None,
        ) as login,
        patch(
            "custom_components.anwesenheit_nachtrag.coordinator.fetch_log_and_uptime",
            return_value=([], 864000),
        ) as fetch,
    ):
        yield login, fetch
