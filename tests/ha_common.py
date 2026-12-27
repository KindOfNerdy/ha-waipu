"""MockConfigEntry and time helpers from whichever Home Assistant test
harness is installed: the official pytest-homeassistant (HA 2026.11+, used
by requirements_test.txt) or the older community package
pytest-homeassistant-custom-component."""
from __future__ import annotations

try:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )
except ImportError:
    from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

__all__ = ["MockConfigEntry", "async_fire_time_changed"]
