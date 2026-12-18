"""The "new" flag: waipu flags SCHEDULED recordings as isNew too — only
recordings you can already watch (finished or currently recording) may
count as new, in the counter and in every is_new attribute."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import entity_registry as er

from custom_components.waipu.api import Recording, WaipuClient
from custom_components.waipu.const import CONF_DEVICE_ID, DOMAIN
from .ha_common import MockConfigEntry


def _fake_jwt(**claims) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"header.{body}.signature"


VALID_TOKEN = _fake_jwt(
    exp=9999999999,
    userHandle="user-1",
    userAssets={"account": {"subscription": "Perfect Plus"}},
)


async def _fake_login_ok(self, username, password):
    self._access_token = VALID_TOKEN
    self._refresh_token = "refresh-1"


def _rec(rec_id: str, status: str, is_new: bool, hour: int = 19) -> Recording:
    return Recording(
        id=rec_id,
        program_id=None,
        station_id="ard",
        station_display="ARD",
        title=f"Show {rec_id}",
        status=status,
        recording_start_time=datetime(2026, 10, 30, hour, 10, tzinfo=timezone.utc),
        duration_seconds=3600,
        is_new=is_new,
    )


async def test_new_recordings_ignores_scheduled_and_failed(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: "hunter2", CONF_DEVICE_ID: "d1"},
    )
    entry.add_to_hass(hass)
    recordings = [
        _rec("scheduled", "SCHEDULED", True, hour=5),
        _rec("recording", "RECORDING", True),
        _rec("finished", "FINISHED", True),
        _rec("failed", "FAILED", True),
        _rec("seen", "FINISHED", False),
    ]
    with (
        patch.object(WaipuClient, "login", _fake_login_ok),
        patch.object(WaipuClient, "get_stations", AsyncMock(return_value=[])),
        patch.object(WaipuClient, "get_recordings", AsyncMock(return_value=recordings)),
        patch.object(WaipuClient, "get_program_details", AsyncMock(return_value={})),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    new_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_new_recordings")
    all_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_all_recordings")

    new_state = hass.states.get(new_id)
    assert new_state.state == "2"
    assert {r["recording_id"] for r in new_state.attributes["recordings"]} == {"recording", "finished"}
    # The total keeps counting everything, scheduled included — but its
    # is_new flags follow the same rule as the counter.
    all_state = hass.states.get(all_id)
    assert all_state.state == "5"
    assert {r["recording_id"]: r["is_new"] for r in all_state.attributes["recordings"]} == {
        "scheduled": False,
        "recording": True,
        "finished": True,
        "failed": False,
        "seen": False,
    }
    # The calendar describes the next scheduled/running recording (here the
    # earliest one, still only scheduled) — not new either.
    cal_id = registry.async_get_entity_id("calendar", DOMAIN, f"{entry.entry_id}_recordings")
    cal_state = hass.states.get(cal_id)
    assert cal_state.attributes["recording_id"] == "scheduled"
    assert cal_state.attributes["is_new"] is False


async def test_recording_list_carries_episode_info_and_short_description(hass):
    """Episodes of a series are told apart by season/episode and a short
    program text — also the ones without an episode title (a finale)."""
    from dataclasses import replace

    from custom_components.waipu.api import ProgramDetail

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        data={CONF_USERNAME: "user@example.com", CONF_PASSWORD: "hunter2", CONF_DEVICE_ID: "d1"},
    )
    entry.add_to_hass(hass)
    long_text = "Finale! " + "Wer kocht den besten Löffel? " * 10
    recordings = [
        replace(_rec("final", "FINISHED", False, hour=20), program_id="p-final"),
        replace(_rec("semi", "FINISHED", False), program_id="p-semi", season="15", episode="8"),
    ]
    details = {
        "p-final": ProgramDetail(id="p-final", description=long_text),
        "p-semi": ProgramDetail(id="p-semi", description="Halbfinale."),
    }
    with (
        patch.object(WaipuClient, "login", _fake_login_ok),
        patch.object(WaipuClient, "get_stations", AsyncMock(return_value=[])),
        patch.object(WaipuClient, "get_recordings", AsyncMock(return_value=recordings)),
        patch.object(WaipuClient, "get_program_details", AsyncMock(return_value=details)),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    all_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_all_recordings")
    by_id = {r["recording_id"]: r for r in hass.states.get(all_id).attributes["recordings"]}
    final = by_id["final"]
    assert final["description"].startswith("Finale! Wer kocht")
    assert final["description"].endswith("…")
    assert len(final["description"]) <= 120
    assert (final["season"], final["episode"]) == (None, None)
    assert by_id["semi"]["description"] == "Halbfinale."
    assert (by_id["semi"]["season"], by_id["semi"]["episode"]) == ("15", "8")
