"""Sensor platform: 'now' and 'next' program per configured station."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import Program, Recording, RecordingSummary, Station
from .const import (
    CHANNEL_SOURCE_FAVORITES,
    CONF_CHANNEL_SOURCE,
    CONF_SELECTED_CHANNELS,
)
from .coordinator import WaipuCoordinator, recording_is_new
from .entity import WaipuEntity, WaipuProgramEntity, waipu_device


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: WaipuCoordinator = entry.runtime_data
    favorites_view = (
        entry.options.get(CONF_CHANNEL_SOURCE)
        == CHANNEL_SOURCE_FAVORITES
    )
    selected: list[str] | None = entry.options.get(CONF_SELECTED_CHANNELS)
    known: set[str] = set()

    @callback
    def _include(station: Station) -> bool:
        if not station.usable:
            return False
        if favorites_view:
            # Favorites-view mode: follow waipu's own favorite flag live,
            # ignoring any manually saved channel selection.
            return station.favorite
        if selected:
            return station.id in selected
        return station.favorite

    @callback
    def _refresh() -> None:
        if not coordinator.data:
            return
        new_entities: list[SensorEntity] = []
        for station in coordinator.data.stations:
            if station.id in known or not _include(station):
                continue
            known.add(station.id)
            new_entities.append(WaipuNowSensor(coordinator, station.id))
            new_entities.append(WaipuNextSensor(coordinator, station.id))
        if new_entities:
            async_add_entities(new_entities)

    _refresh()
    entry.async_on_unload(coordinator.async_add_listener(_refresh))

    async_add_entities([WaipuRemindersSensor(coordinator)])

    if coordinator.data and coordinator.data.has_dvr:
        async_add_entities(
            [
                WaipuNewRecordingsSensor(coordinator),
                WaipuAllRecordingsSensor(coordinator),
                WaipuRecordingSpaceSensor(coordinator),
            ]
        )


class _WaipuProgramSensor(WaipuProgramEntity, SensorEntity):
    """Base for the 'jetzt'/'danach' sensors.

    Flips over right when the program ends — see WaipuProgramEntity.
    """

    _attr_icon = "mdi:television-classic"

    def __init__(self, coordinator: WaipuCoordinator, station_id: str) -> None:
        super().__init__(coordinator)
        self._station_id = station_id

    def _boundary_station(self) -> Station | None:
        return self._station

    @property
    def _station(self) -> Station | None:
        return self.coordinator.station(self._station_id)

    def _program(self) -> Program | None:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return self._station is not None

    @property
    def entity_picture(self) -> str | None:
        program = self._program()
        if program and program.preview_image:
            return program.preview_image
        station = self._station
        return station.logo_url() if station else None

    @property
    def native_value(self) -> str | None:
        program = self._program()
        return program.title if program else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        program = self._program()
        if not program:
            return {}
        attrs: dict[str, Any] = {
            "program_id": program.id,
            "station_id": program.station_id,
            "start_time": program.start_time.isoformat(),
            "stop_time": program.stop_time.isoformat(),
            "duration_minutes": int(program.duration.total_seconds() // 60),
            "episode_title": program.episode_title,
            "genre": program.genre,
            "series_id": program.series_id,
            "recording_forbidden": program.recording_forbidden,
        }
        # Not in the EPG grid — fetched separately per program id, so this
        # may briefly be missing right after a program changes.
        detail = self.coordinator.program_detail(program.id)
        if detail:
            attrs["description"] = detail.description
            attrs["parental_guidance"] = detail.parental_guidance
            attrs["rerun"] = detail.rerun
        return attrs


class WaipuNowSensor(_WaipuProgramSensor):
    def __init__(self, coordinator: WaipuCoordinator, station_id: str) -> None:
        super().__init__(coordinator, station_id)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{station_id}_now"
        st = coordinator.station(station_id)
        name = st.display_name if st else station_id
        self._attr_translation_key = "now"
        self._attr_translation_placeholders = {"station": name}

    def _program(self) -> Program | None:
        st = self._station
        return st.current_program() if st else None


class WaipuNextSensor(_WaipuProgramSensor):
    def __init__(self, coordinator: WaipuCoordinator, station_id: str) -> None:
        super().__init__(coordinator, station_id)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{station_id}_next"
        st = coordinator.station(station_id)
        name = st.display_name if st else station_id
        self._attr_translation_key = "next"
        self._attr_translation_placeholders = {"station": name}

    def _program(self) -> Program | None:
        st = self._station
        return st.next_program() if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        st = self._station
        if st:
            attrs["upcoming"] = [
                {
                    "program_id": p.id,
                    "title": p.title,
                    "episode_title": p.episode_title,
                    "start_time": p.start_time.isoformat(),
                    "series_id": p.series_id,
                }
                for p in st.upcoming_programs()
            ]
        return attrs


# Enough to tell episodes apart ("Finale! Wer kocht …"); the calendar has it all.
RECORDING_DESCRIPTION_MAX = 120


def _short(text: str | None, limit: int) -> str | None:
    """`text` cut at a word boundary to at most `limit` characters, with "…"."""
    if not text or len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0] or text[: limit - 1]
    return cut.rstrip(" ,;:–-") + "…"


def _recording_list(
    recordings: list[Recording], coordinator: WaipuCoordinator
) -> list[dict[str, Any]]:
    """Title, recording date, image and the ids needed to act on an entry, newest
    first — shared by both recording sensors below."""
    ordered = sorted(
        recordings,
        key=lambda r: r.recording_start_time or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return [
        {
            "title": r.title,
            "episode_title": r.episode_title,
            "season": r.season,
            "episode": r.episode,
            "description": _short(coordinator.recording_description(r), RECORDING_DESCRIPTION_MAX),
            "date": r.recording_start_time.isoformat() if r.recording_start_time else None,
            "status": r.status,  # SCHEDULED | RECORDING | FINISHED | FAILED
            "is_new": recording_is_new(r),
            "fully_watched": r.fully_watched,
            "partially_watched": r.partially_watched,
            "position_percentage": r.position_percentage,
            "image": r.preview_image,
            "station_id": r.station_id,
            "recording_id": r.id,  # for waipu.delete_recording
            "series_id": r.series_id,  # for waipu.delete_serial_recording
            "recording_group": r.recording_group,  # episodes of one series share it
        }
        for r in ordered
    ]


class WaipuNewRecordingsSensor(WaipuEntity, SensorEntity):
    """Count of unwatched recordings — grouped with the recordings calendar."""

    _attr_icon = "mdi:movie-plus"
    # One entry per episode: too big for the history, and nobody needs it there.
    _unrecorded_attributes = frozenset({"recordings"})
    _attr_translation_key = "new_recordings"

    def __init__(self, coordinator: WaipuCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_new_recordings"
        # Own "waipu Aufnahmen" device — recording management is its own
        # concern, separate from "waipu Wiedergabe" (TV playback control)
        # and the per-channel "waipu Senderübersicht" device.
        self._attr_device_info = waipu_device(coordinator, "recordings")

    def _new_recordings(self) -> list[Recording]:
        if not self.coordinator.data:
            return []
        return [r for r in self.coordinator.data.recordings if recording_is_new(r)]

    @property
    def native_value(self) -> int:
        return len(self._new_recordings())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"recordings": _recording_list(self._new_recordings(), self.coordinator)}


class WaipuAllRecordingsSensor(WaipuEntity, SensorEntity):
    """Total recording count — grouped with the recordings calendar."""

    _attr_icon = "mdi:movie-roll"
    # One entry per episode: too big for the history, and nobody needs it there.
    _unrecorded_attributes = frozenset({"recordings"})
    _attr_translation_key = "all_recordings"

    def __init__(self, coordinator: WaipuCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_all_recordings"
        self._attr_device_info = waipu_device(coordinator, "recordings")

    def _recordings(self) -> list[Recording]:
        if not self.coordinator.data:
            return []
        return list(self.coordinator.data.recordings)

    @property
    def native_value(self) -> int:
        return len(self._recordings())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        recordings = self._recordings()
        by_status: dict[str, int] = {}
        for r in recordings:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        return {"by_status": by_status, "recordings": _recording_list(recordings, self.coordinator)}


class WaipuRecordingSpaceSensor(WaipuEntity, SensorEntity):
    """Recording time left on the cloud DVR, as the app shows it."""

    _attr_icon = "mdi:harddisk"
    _attr_translation_key = "recording_space"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: WaipuCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_recording_space"
        self._attr_device_info = waipu_device(coordinator, "recordings")

    @property
    def _summary(self) -> RecordingSummary | None:
        data = self.coordinator.data
        return data.recording_summary if data else None

    @property
    def available(self) -> bool:
        return super().available and self._summary is not None

    @property
    def native_value(self) -> float | None:
        summary = self._summary
        return summary.available_hours if summary else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        summary = self._summary
        if not summary:
            return {}
        used = summary.finished_seconds
        return {
            "used_hours": round(used / 3600, 1) if used is not None else None,
            "finished_recordings": summary.finished_count,
            "lost_recordings": summary.lost_count,
        }


class WaipuRemindersSensor(WaipuEntity, SensorEntity):
    """The reminders ("erinnern und umschalten"): state = when the next one
    starts; attributes = all reminders and the coming starts (for the card)."""

    _attr_icon = "mdi:bell-ring-outline"
    _attr_translation_key = "reminders"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _unrecorded_attributes = frozenset({"reminders", "upcoming"})

    def __init__(self, coordinator: WaipuCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_reminders"
        self._attr_device_info = waipu_device(coordinator, "player")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.coordinator.reminders:
            self.async_on_remove(
                self.coordinator.reminders.async_add_listener(self.async_write_ha_state)
            )

    @property
    def native_value(self) -> datetime | None:
        manager = self.coordinator.reminders
        return manager.next_start if manager else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        manager = self.coordinator.reminders
        return manager.as_attributes() if manager else {"reminders": [], "upcoming": []}
