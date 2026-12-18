"""DataUpdateCoordinator for the waipu.tv integration."""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

if TYPE_CHECKING:
    from .reminders import ReminderManager

from .api import (
    OnDemandPlayback,
    ProgramDetail,
    Recording,
    RecordingSummary,
    Station,
    TvPlayback,
    WaipuApiError,
    WaipuAuthError,
    WaipuClient,
    WaipuPermissionError,
)
from .const import (
    CHANNEL_SOURCE_FAVORITES,
    CONF_CHANNEL_SOURCE,
    CONF_ANDROID_TV_REMOTE,
    CONF_APPLE_TV_ENTITY,
    CONF_ADB_ENTITY,
    CONF_SELECTED_CHANNELS,
    EPG_CACHE_TTL_MIN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EPG_LOOKAHEAD,
    EPG_LOOKBEHIND,
    RECORDING_WATCHABLE_STATUSES,
    subscription_has_dvr,
)

_LOGGER = logging.getLogger(__name__)

RECENT_STATIONS_KEPT = 10
# How long a program without detail waits before it is asked for again.
DETAIL_RETRY = timedelta(hours=1)

# (options key, human-readable label for the Repairs issue) — checked on
# every successful poll, see WaipuCoordinator._check_configured_entities.
MISSING_ENTITY_CHECKS = (
    (CONF_APPLE_TV_ENTITY, "Apple TV media_player"),
    (CONF_ANDROID_TV_REMOTE, "Android TV remote"),
    (CONF_ADB_ENTITY, "Android Debug Bridge media_player"),
)


def recording_is_new(rec: Recording) -> bool:
    """waipu's isNew, but only for recordings you can already watch —
    waipu flags SCHEDULED ones as new too. Used for every count, list and
    "new" label, so they all agree."""
    return rec.is_new and rec.status in RECORDING_WATCHABLE_STATUSES


@dataclass
class WaipuData:
    stations: list[Station]
    recordings: list[Recording]
    subscription: str
    user_handle: str
    # DVR fill level; None without DVR or when waipu didn't answer.
    recording_summary: RecordingSummary | None = None

    @property
    def has_dvr(self) -> bool:
        return subscription_has_dvr(self.subscription)


class WaipuCoordinator(DataUpdateCoordinator[WaipuData]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: WaipuClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.entry = entry
        self.client = client
        # Set up right after (reminders.ReminderManager); None in tests
        # that build a bare coordinator.
        self.reminders: ReminderManager | None = None
        # Shared "what's currently tuned" state — lives here rather than on
        # WaipuMediaPlayer so services and other entities read the same
        # value, kept in sync via async_update_listeners().
        # Whether the TV itself is off is derived live from its real state
        # (see media_player.is_target_off), not tracked as a flag here.
        self._selected_station_id: str | None = None
        # Channels watched before, newest first — tells apart a program
        # that airs on several channels at once (see api.pick_station).
        self.recent_station_ids: list[str] = []
        # A recording/waiputhek video playing instead of live TV — set when
        # one is played from HA, or recognized via the TV's media session
        # (tv_follow.py). Wins over selected_station_id while set.
        self._on_demand: OnDemandPlayback | None = None
        # How far behind live the TV plays (restart/pause, as the TV reports):
        # the shown program is the one airing that long ago.
        self.timeshift: timedelta = timedelta(0)
        # Bumped on every playback change; lets tv_follow tell whether
        # something else (HA tuning/playing) happened since it last applied.
        self.playback_generation = 0
        # What the TV last said waipu plays (tv_follow.py; None without an
        # ADB entity, or while waipu isn't in front) and a way to ask it
        # again shortly, after HA itself changed the playback.
        self.tv_playback: TvPlayback | None = None
        self.tv_refresh: Callable[[], None] | None = None
        # Detail (description/FSK/rerun) for the "now"/"next" program of each
        # visible station, plus every recording's program — fetched lazily
        # and cached by program id, since the grid/recordings endpoints
        # don't return it and it's one request per program. Persists across
        # refreshes so an unchanged program (usually relevant for tens of
        # minutes to weeks, for a scheduled recording) isn't re-fetched
        # every cycle.
        self._program_detail_cache: dict[str, ProgramDetail] = {}
        self._program_detail_misses: dict[str, datetime] = {}

    # --- What's playing -----------------------------------------------------
    @property
    def selected_station_id(self) -> str | None:
        return self._selected_station_id

    @selected_station_id.setter
    def selected_station_id(self, station_id: str | None) -> None:
        """Tune live TV: also ends any recording/VOD and timeshift."""
        self._selected_station_id = station_id
        if station_id:
            recent = [st for st in self.recent_station_ids if st != station_id]
            self.recent_station_ids = [station_id, *recent][:RECENT_STATIONS_KEPT]
        self._on_demand = None
        self.timeshift = timedelta(0)
        self.playback_generation += 1

    @property
    def on_demand(self) -> OnDemandPlayback | None:
        return self._on_demand

    def set_on_demand(self, playback: OnDemandPlayback | None) -> None:
        """A recording/VOD now plays (the live channel is kept for later)."""
        self._on_demand = playback
        self.timeshift = timedelta(0)
        self.playback_generation += 1

    def _selected_station_ids(self, all_stations: list[Station]) -> list[str]:
        if (
            self.entry.options.get(CONF_CHANNEL_SOURCE)
            == CHANNEL_SOURCE_FAVORITES
        ):
            # Favorites-view mode: follow waipu's own favorite flag live,
            # ignoring any manually saved channel selection.
            return [s.id for s in all_stations if s.favorite and s.usable]
        selected = self.entry.options.get(CONF_SELECTED_CHANNELS)
        if selected:
            return [s.id for s in all_stations if s.id in set(selected)]
        # No selection yet → fetch EPG for favorites only to keep the load down
        favs = [s.id for s in all_stations if s.favorite and s.usable]
        if favs:
            return favs
        return [s.id for s in all_stations if s.usable][:25]

    async def _refresh_program_details(
        self, stations: list[Station], recordings: list[Recording], now: datetime
    ) -> None:
        wanted: set[str] = set()
        for s in stations:
            cur = s.current_program(now)
            nxt = s.next_program(now)
            if cur:
                wanted.add(cur.id)
            if nxt:
                wanted.add(nxt.id)
        on_air = set(wanted)
        for r in recordings:
            if r.program_id:
                wanted.add(r.program_id)

        # Old episodes often have no detail any more: ask again only hourly.
        # What's on air now or next is asked for on every refresh.
        missing = [
            pid
            for pid in wanted
            if pid not in self._program_detail_cache
            and (
                pid in on_air
                or now - self._program_detail_misses.get(pid, datetime.min.replace(tzinfo=timezone.utc))
                > DETAIL_RETRY
            )
        ]
        if missing:
            fetched = await self.client.get_program_details(missing)
            self._program_detail_cache.update(fetched)
            self._program_detail_misses.update({pid: now for pid in missing if pid not in fetched})

        # Drop entries that fell out of the now/next window instead of
        # growing the cache forever.
        self._program_detail_cache = {
            pid: d for pid, d in self._program_detail_cache.items() if pid in wanted
        }
        self._program_detail_misses = {
            pid: t for pid, t in self._program_detail_misses.items() if pid in wanted
        }

    async def _async_update_data(self) -> WaipuData:
        now = datetime.now(timezone.utc)
        try:
            stations = await self.client.get_stations()
            subscription = self.client.subscription
            user_handle = self.client.user_handle

            station_ids = self._selected_station_ids(stations)
            if station_ids:
                epg = await self.client.get_programs_in_window(
                    station_ids,
                    start=now - EPG_LOOKBEHIND,
                    end=now + EPG_LOOKAHEAD,
                    cache_ttl=timedelta(minutes=EPG_CACHE_TTL_MIN),
                )
            else:
                epg = {}

            enriched: list[Station] = []
            for s in stations:
                if s.id in epg:
                    enriched.append(replace(s, programs=tuple(epg[s.id])))
                else:
                    enriched.append(s)

            recordings: list[Recording] = []
            recording_summary: RecordingSummary | None = None
            if subscription_has_dvr(subscription):
                try:
                    recordings = await self.client.get_recordings()
                except WaipuPermissionError:
                    _LOGGER.info(
                        "Subscription '%s' does not allow listing recordings",
                        subscription,
                    )
                try:
                    recording_summary = await self.client.get_recording_summary()
                except (WaipuApiError, WaipuPermissionError) as err:
                    # Only the free-space sensor depends on it.
                    _LOGGER.debug("Recording summary unavailable: %s", err)

            await self._refresh_program_details(enriched, recordings, now)
            self._check_configured_entities()

            _LOGGER.debug(
                "waipu refresh: subscription=%r, %d stations (%d usable), %d EPG slots, %d recordings",
                subscription,
                len(enriched),
                sum(1 for s in enriched if s.usable),
                sum(len(p) for p in epg.values()),
                len(recordings),
            )

            return WaipuData(
                stations=enriched,
                recordings=recordings,
                subscription=subscription,
                user_handle=user_handle,
                recording_summary=recording_summary,
            )
        except WaipuAuthError as err:
            # Triggers HA's native reauth flow (config_flow.py's
            # async_step_reauth) instead of just leaving entities
            # "unavailable" with no path back to a working state.
            raise ConfigEntryAuthFailed(f"Authentication failed: {err}") from err
        except WaipuApiError as err:
            raise UpdateFailed(f"API error: {err}") from err

    # --- Convenience accessors used by entity platforms ---------------------
    def station(self, station_id: str) -> Station | None:
        if not self.data:
            return None
        return next((s for s in self.data.stations if s.id == station_id), None)

    @property
    def station_ids(self) -> list[str]:
        if not self.data:
            return []
        return [s.id for s in self.data.stations]

    def program_detail(self, program_id: str) -> ProgramDetail | None:
        return self._program_detail_cache.get(program_id)

    def recording_description(self, rec: Recording) -> str | None:
        """The program text of a recording, once its detail is fetched."""
        detail = self.program_detail(rec.program_id) if rec.program_id else None
        return detail.description if detail else None

    def _check_configured_entities(self) -> None:
        """Raise a Repairs issue for any configured Apple TV/Android TV
        entity that no longer exists (renamed, removed, that integration
        reconfigured) — otherwise this only ever surfaces as a service
        call failing or an entity going unavailable, with nothing
        pointing at the actual fix (reselect it under Configure)."""
        for conf_key, label in MISSING_ENTITY_CHECKS:
            entity_id = self.entry.options.get(conf_key)
            issue_id = f"{self.entry.entry_id}_missing_{conf_key}"
            if entity_id and self.hass.states.get(entity_id) is None:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="missing_configured_entity",
                    translation_placeholders={"field": label, "entity_id": entity_id},
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)


def first_coordinator(hass: HomeAssistant) -> WaipuCoordinator:
    """The loaded entry's coordinator — services and the dashboard API act
    on the first (normally only) waipu account."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise HomeAssistantError("waipu.tv integration is not loaded")
    return entries[0].runtime_data
