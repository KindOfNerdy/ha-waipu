"""Async client for the (unofficial) waipu.tv API.

Targets the post-2025 API generation:
  * EPG comes from epg-cache.waipu.tv (grid slots, auth-free)
  * Station catalog from web-proxy.waipu.tv/v2/station-config (auth-free)
  * User station settings from user-stations.waipu.tv (auth)
  * Recordings v4 from recording.waipu.tv (auth)
  * Serial (series) recordings from recording-scheduler.waipu.tv (auth) —
    a separate service from single recordings above; a rule's id is the
    recordingGroup of its recordings.
Endpoints and media types follow the waipu Android TV app (re-checked
against 2026.22.1 and live on 2026-11-20).

Reverse-engineered from the play.waipu.tv web bundle. Anything marked
``# inferred`` was not directly observable and may need adjustment if
the API talks back.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable

import aiohttp

_LOGGER = logging.getLogger(__name__)

# --- Endpoints ---------------------------------------------------------------
AUTH_URL = "https://auth.waipu.tv/oauth/token"
STATION_CATALOG_URL = "https://web-proxy.waipu.tv/v2/station-config"
USER_STATIONS_URL = "https://user-stations.waipu.tv/api/stations"
GRID_SLOT_URL = "https://epg-cache.waipu.tv/api/grid/{station_id}/{slot}"
PROGRAM_DETAIL_URL = "https://epg-cache.waipu.tv/api/programs/{program_id}"
RECORDINGS_URL = "https://recording.waipu.tv/api/recordings"
RECORDINGS_SUMMARY_URL = "https://recording.waipu.tv/api/recordings/summary"
RECORDINGS_STOP_URL = "https://recording.waipu.tv/api/recordings/{recording_id}/stop"
SERIALS_URL = "https://recording-scheduler.waipu.tv/api/serials"
SERIALS_DELETE_URL = "https://recording-scheduler.waipu.tv/api/delete-requests"

CLIENT_BASIC_AUTH = "Basic YW5kcm9pZENsaWVudDpzdXBlclNlY3JldA=="

ACCEPT_RECORDINGS = "application/vnd.waipu.recordings-v4+json"
# A series' episodes change rarely; their overview entry tells when.
EPISODES_CACHE_TTL_SEC = 30 * 60
ACCEPT_RECORDING_SUMMARY = "application/vnd.waipu.recording-summary-v2+json"
ACCEPT_RECORDING = "application/vnd.waipu.recording-v4+json"  # single-recording variant, e.g. stop
CONTENT_CREATE_RECORDING = "application/vnd.waipu.recording-create-v4+json"
CONTENT_DELETE_RECORDINGS = "application/vnd.waipu.recording-ids-v4+json"
CONTENT_CREATE_SERIAL = "application/vnd.waipu.recording-scheduler-serials-v1+json"
ACCEPT_SERIAL = "application/vnd.waipu.recording-scheduler-serial-recording-v1+json"
CONTENT_DELETE_SERIAL = "application/vnd.waipu.recording-scheduler-delete-serial-recordings-v1+json"
ACCEPT_SERIAL_LIST = "application/vnd.waipu.recording-scheduler-serial-recordings-v1+json"

DEFAULT_USER_AGENT = "ha-waipu"
DEFAULT_LOGO_RESOLUTION = "320x180"
DEFAULT_LOGO_SHAPE = "standard"
DEFAULT_IMAGE_RESOLUTION = "480x270"
SLOT_HOURS = 4


# --- Errors ------------------------------------------------------------------
class WaipuError(Exception):
    pass


class WaipuAuthError(WaipuError):
    pass


class WaipuPermissionError(WaipuError):
    pass


class WaipuApiError(WaipuError):
    pass


# --- Data classes ------------------------------------------------------------
@dataclass(frozen=True)
class Program:
    id: str
    title: str
    start_time: datetime
    stop_time: datetime
    station_id: str
    episode_title: str | None = None
    genre: str | None = None
    preview_image: str | None = None
    series_id: str | None = None
    recording_forbidden: bool = False

    @property
    def duration(self) -> timedelta:
        return self.stop_time - self.start_time

    def is_live_now(self, ref: datetime | None = None) -> bool:
        now = ref or datetime.now(timezone.utc)
        return self.start_time <= now < self.stop_time


@dataclass(frozen=True)
class Station:
    id: str
    display_name: str
    description: str | None
    logo_template_url: str | None
    stream_qualities: tuple[str, ...]
    recording_forbidden: bool
    favorite: bool = False
    visible: bool = True
    locked: bool = False
    omitted: bool = False
    stream_quality: str = "hd"
    programs: tuple[Program, ...] = field(default_factory=tuple)

    @property
    def usable(self) -> bool:
        return self.visible and not self.locked and not self.omitted

    def logo_url(
        self,
        *,
        resolution: str = DEFAULT_LOGO_RESOLUTION,
        shape: str = DEFAULT_LOGO_SHAPE,
        quality: str | None = None,
    ) -> str | None:
        if not self.logo_template_url:
            return None
        q = quality or self.stream_quality
        return (
            self.logo_template_url
            .replace("${streamQuality}", q)
            .replace("${shape}", shape)
            .replace("${resolution}", resolution)
        )

    def current_program(self, ref: datetime | None = None) -> Program | None:
        now = ref or datetime.now(timezone.utc)
        for p in self.programs:
            if p.is_live_now(now):
                return p
        return None

    def _future_programs(self, now: datetime) -> list[Program]:
        return sorted(
            (p for p in self.programs if p.start_time > now),
            key=lambda p: p.start_time,
        )

    def next_program(self, ref: datetime | None = None) -> Program | None:
        future = self._future_programs(ref or datetime.now(timezone.utc))
        return future[0] if future else None

    def upcoming_programs(self, ref: datetime | None = None) -> tuple[Program, ...]:
        """Future programs beyond the immediate next one, within the
        already-fetched EPG window (see EPG_LOOKAHEAD in const.py) —
        sorted by start time."""
        future = self._future_programs(ref or datetime.now(timezone.utc))
        return tuple(future[1:])


# How far around a program's start/stop a reported title still counts as that
# program: the TV and the EPG don't flip over at exactly the same second.
TITLE_MATCH_TOLERANCE = timedelta(minutes=3)


def normalize_title(title: str) -> str:
    """Comparison key for program titles: case and whitespace insensitive,
    ignoring punctuation at either end (the TV reported the recording
    "JENKE." — the dot is waipu's spelling, not always the API's)."""
    return " ".join(title.casefold().split()).strip(_TITLE_EDGE_CHARS)


_TITLE_EDGE_CHARS = " .,;:!?-–—\"'„“”«»"


def stations_airing(
    stations: list[Station], title: str | None, ref: datetime | None = None
) -> list[str]:
    """Ids of the stations whose program around `ref` is called `title`.

    Used to follow a channel switch made on the TV itself: the TV reports
    what waipu plays, but only the program title, never the channel."""
    wanted = normalize_title(title) if title else ""
    if not wanted:
        return []
    now = ref or datetime.now(timezone.utc)
    return [
        st.id
        for st in stations
        if any(
            p.start_time - TITLE_MATCH_TOLERANCE <= now < p.stop_time + TITLE_MATCH_TOLERANCE
            and normalize_title(p.title) == wanted
            for p in st.programs
        )
    ]


def pick_station(hits: list[str], preferred: Iterable[str | None] = ()) -> str | None:
    """The one station among `hits`. Several (the same program on several
    channels at once) resolve to the first of `preferred` among them —
    the tuned channel, then the ones watched before, newest first — else
    to None: a wrong channel is worse than none."""
    if len(hits) == 1:
        return hits[0]
    return next((st for st in preferred if st and st in hits), None)


# --- What waipu plays, per the TV's Android media session -------------------
# `dumpsys media_session` over ADB (seen live on 2026-11-26, Philips Android
# TV 12, native waipu app) has, for the session of package de.exaring.waipu:
#   active=true
#   state=PlaybackState {state=3, position=1795691853687, ..., speed=1.0, ...}
#   metadata: size=2, description=<program title>, null, null
# state 3 = playing, 2 = paused, 6 = buffering. Live TV: position is the
# Unix time (ms) of the moment being watched — it lags behind now with
# restart/timeshift. Only the title, never a channel or recording id, no
# image and no duration.
# Ads (broadcast or inserted by waipu) are invisible. Remote keys:
# MEDIA_PLAY_PAUSE toggles; MEDIA_FAST_FORWARD/REWIND step ±30 s after a
# ~2–3 s scrub bar (live: not before the program start). Where a program
# has seekingForbidden, waipu ignores seeks ("Spulen nicht verfügbar").
PLAYBACK_RECORDING = "recording"
PLAYBACK_VOD = "vod"
# A live position is a Unix timestamp (~1.8e9 s); anything on demand is a
# few hours at most. 1e7 s (~115 days) sits safely in between.
LIVE_POSITION_MIN = 10_000_000.0
# Below this, a lag behind live is just stream latency, not timeshift.
TIMESHIFT_MIN = timedelta(minutes=1)


@dataclass(frozen=True)
class TvPlayback:
    """What the TV says waipu plays (see parse_media_session)."""
    title: str
    # Seconds: live TV the Unix time being watched, on demand the spot in
    # the recording/video.
    position: float | None = None
    position_updated_at: datetime | None = None
    playing: bool = True

    @property
    def is_live(self) -> bool | None:
        """True live TV, False on demand, None if the TV doesn't say."""
        if self.position is None:
            return None
        return self.position >= LIVE_POSITION_MIN

    def watched_time(self, now: datetime) -> datetime | None:
        """For live TV: the moment being watched (lags behind `now` with
        restart/timeshift). None if not live or unknown."""
        if not self.is_live or self.position is None:
            return None
        watched = datetime.fromtimestamp(self.position, timezone.utc)
        if self.playing and self.position_updated_at:
            watched += max(now - self.position_updated_at, timedelta(0))
        return min(watched, now)


# Android's PlaybackState.state values that mean "something is playing".
_SESSION_PLAYING_STATES = {3, 6}  # playing, buffering
_SESSION_PAUSED_STATE = 2
_SESSION_STATE_RE = re.compile(r"state=PlaybackState \{state=(\d+), position=(-?\d+)")
_SESSION_TITLE_PREFIX = "description="


def media_session_command(package: str) -> str:
    """Shell command (run on the TV over ADB) printing `package`'s media
    session — the lines parse_media_session reads, little else."""
    return f"dumpsys media_session | grep -A 14 'package={package}'"


def parse_media_session(text: str | None, package: str, now: datetime) -> TvPlayback | None:
    """What `package` plays per `dumpsys media_session`, or None if it has
    no active session with a title (app closed, menu, stopped)."""
    if not text:
        return None
    lines = iter(text.splitlines())
    marker = f"package={package}"
    if not any(line.strip() == marker for line in lines):
        return None
    active = False
    state: int | None = None
    position_ms: int | None = None
    title: str | None = None
    for raw in lines:
        line = raw.strip()
        if line.startswith("package="):
            break  # the next app's session
        if line == "active=true":
            active = True
        elif match := _SESSION_STATE_RE.search(line):
            state, position_ms = int(match[1]), int(match[2])
        elif line.startswith("metadata:") and _SESSION_TITLE_PREFIX in line:
            # MediaDescription prints "title, subtitle, description"; the
            # title itself may contain ", " ("Hart, aber fair").
            described = line.split(_SESSION_TITLE_PREFIX, 1)[1]
            title = described.rsplit(", ", 2)[0].strip()
    if not active or not title or title == "null":
        return None
    if state not in _SESSION_PLAYING_STATES and state != _SESSION_PAUSED_STATE:
        return None
    return TvPlayback(
        title=title,
        position=position_ms / 1000 if position_ms is not None and position_ms >= 0 else None,
        position_updated_at=now,
        playing=state in _SESSION_PLAYING_STATES,
    )


@dataclass(frozen=True)
class LivePlayback:
    # None: live TV, but the title airs on several channels at once and
    # nothing says which of them it is.
    station_id: str | None
    # How far behind live the TV plays (restart/pause); 0 for plain live.
    timeshift: timedelta = timedelta(0)


@dataclass(frozen=True)
class OnDemandPlayback:
    """A recording or a waiputhek video playing instead of live TV."""
    kind: str  # PLAYBACK_RECORDING | PLAYBACK_VOD
    title: str
    image: str | None = None
    recording: Recording | None = None
    # VOD only because the title matched no recording — maybe a recording
    # that finished after the last poll; worth re-checking on the next one.
    tentative: bool = False


def match_recording_by_title(
    recordings: list[Recording], title: str | None
) -> Recording | None:
    """The watchable recording called `title` (or whose episode title it
    is). Several hits (episodes of one series) → the one most likely being
    watched: started but not finished, else the newest."""
    if not title:
        return None
    wanted = normalize_title(title)
    if not wanted:
        return None
    hits = [
        r
        for r in recordings
        if r.status in ("RECORDING", "FINISHED")  # const.RECORDING_WATCHABLE_STATUSES
        and (
            normalize_title(r.title) == wanted
            or (r.episode_title and normalize_title(r.episode_title) == wanted)
        )
    ]
    if not hits:
        return None
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return max(
        hits,
        key=lambda r: (
            r.partially_watched and not r.fully_watched,
            r.recording_start_time or oldest,
        ),
    )


def classify_tv_playback(
    stations: list[Station],
    recordings: list[Recording],
    tv: TvPlayback,
    *,
    preferred: Iterable[str | None] = (),
    now: datetime | None = None,
) -> LivePlayback | OnDemandPlayback | None:
    """What the TV plays: a live channel, a recording, a waiputhek video —
    or None if that can't be told yet (keep showing what was shown).

    Live TV is matched against the EPG at the moment actually being
    watched, so restart/timeshift finds the right program even after it
    ended live. On demand is matched against the recordings by title;
    no hit means waiputhek.
    """
    now = now or datetime.now(timezone.utc)
    live = tv.is_live
    if live is not False:
        watched = tv.watched_time(now) or now
        hits = stations_airing(stations, tv.title, watched)
        station_id = pick_station(hits, preferred)
        if station_id or (live and hits):
            lag = now - watched
            return LivePlayback(station_id, lag if lag >= TIMESHIFT_MIN else timedelta(0))
        if live:
            return None
    recording = match_recording_by_title(recordings, tv.title)
    if recording:
        return OnDemandPlayback(
            PLAYBACK_RECORDING,
            recording.title,
            image=recording.preview_image,
            recording=recording,
        )
    if live is False:
        # Nothing but the title says what it is — maybe a recording that
        # isn't listed yet, so it stays tentative.
        return OnDemandPlayback(PLAYBACK_VOD, tv.title, tentative=True)
    return None


@dataclass(frozen=True)
class ProgramDetail:
    """Extra info from the (auth-free) program detail endpoint.

    Not returned by the EPG grid — only fetched on demand for programs
    actually shown as a sensor's current/next value, since it's one
    request per program id.
    """
    id: str
    description: str | None = None
    parental_guidance: str | None = None  # inferred: e.g. "fsk-0", "fsk-16"
    pin_required: bool = False
    rerun: bool = False
    # Per-program playback rights (restrictions.*). These reflect the
    # user's package — unlike station-config's per-station flags, which
    # forbid everything on e.g. ProSieben/SAT.1 although pausing/recording
    # works there (seen live 2026-11-09: ProSieben program had only
    # seekingForbidden; the TV then shows "Spulen nicht verfügbar").
    pause_forbidden: bool = False
    seeking_forbidden: bool = False
    instant_restart_forbidden: bool = False


@dataclass(frozen=True)
class Recording:
    id: str
    program_id: str | None
    station_id: str
    station_display: str | None
    title: str
    status: str  # SCHEDULED | RECORDING | FINISHED | FAILED
    recording_start_time: datetime | None
    duration_seconds: int
    epg_start_time: datetime | None = None
    genre: str | None = None
    preview_image: str | None = None
    episode_title: str | None = None
    season: str | None = None
    episode: str | None = None
    series_id: str | None = None
    position_percentage: int = 0
    fully_watched: bool = False
    partially_watched: bool = False
    is_new: bool = False
    locked: bool = False
    recording_group: int | None = None
    total_episode_count: int | None = None
    new_episode_count: int | None = None

    @property
    def duration(self) -> timedelta:
        return timedelta(seconds=self.duration_seconds)


@dataclass(frozen=True)
class RecordingSummary:
    """The DVR's fill level, as the app shows it ("140 Std. noch verfügbar")."""
    available_hours: float | None = None
    finished_seconds: int | None = None
    finished_count: int | None = None
    lost_count: int | None = None


@dataclass(frozen=True)
class SerialRecording:
    """A "record the whole series" rule — distinct from an individual
    Recording. Its `id` is the `recordingGroup` of the recordings it
    makes (live-checked 2026-11-20); `GET api/serials` lists only id and
    channel, which is all delete_serial_recording needs."""
    id: str
    channel: str | None = None  # inferred
    title: str | None = None  # inferred
    series_id: str | None = None  # inferred


TokenPersistCallback = Callable[[str | None, str | None], Awaitable[None]]


# --- JWT helpers -------------------------------------------------------------
def decode_jwt(token: str) -> dict[str, Any]:
    try:
        _, payload, _ = token.split(".")
    except ValueError as err:
        raise WaipuError("Malformed JWT") from err
    payload = payload.replace("_", "/").replace("-", "+")
    padding = "=" * (-len(payload) % 4)
    return json.loads(base64.b64decode(payload + padding))


def jwt_is_valid(token: str | None, threshold_sec: int = 0) -> bool:
    if not token:
        return False
    try:
        exp = float(decode_jwt(token).get("exp", 0))
        return time.time() < (exp - threshold_sec)
    except WaipuError:
        return False


# --- Slot helpers ------------------------------------------------------------
def slot_start_for(ts: datetime, slot_hours: int = SLOT_HOURS) -> datetime:
    """Round a datetime down to the slot boundary (UTC)."""
    utc = ts.astimezone(timezone.utc)
    hour = (utc.hour // slot_hours) * slot_hours
    return utc.replace(hour=hour, minute=0, second=0, microsecond=0)


def slots_covering(start: datetime, end: datetime) -> list[datetime]:
    """All slot start timestamps whose 4h window overlaps [start, end)."""
    first = slot_start_for(start)
    out: list[datetime] = []
    cur = first
    while cur < end:
        out.append(cur)
        cur = cur + timedelta(hours=SLOT_HOURS)
    return out


def format_slot(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- Image helpers -----------------------------------------------------------
def fill_image_url(url: str | None, resolution: str = DEFAULT_IMAGE_RESOLUTION) -> str | None:
    if not url:
        return None
    return url.replace("${resolution}", resolution)


# --- Client ------------------------------------------------------------------
class WaipuClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        device_id: str,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
        on_token_change: TokenPersistCallback | None = None,
        refresh_threshold_sec: int = 60,
    ) -> None:
        self._session = session
        self._device_id = device_id
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._user_agent = user_agent
        self._on_token_change = on_token_change
        self._refresh_threshold = refresh_threshold_sec
        self._token_lock = asyncio.Lock()
        self._username: str | None = None
        self._password: str | None = None
        # (station_id, slot_start) -> (fetched_at, programs). TTL is
        # passed in per-call to get_grid_slot/get_programs_in_window
        # (EPG_CACHE_TTL_MIN, set by the coordinator), not fixed here.
        self._grid_slot_cache: dict[tuple[str, datetime], tuple[datetime, list[Program]]] = {}
        # recordingGroup -> (overview signature, fetched_at monotonic, episodes)
        self._episode_cache: dict[int, tuple[tuple[Any, ...], float, list[Recording]]] = {}

    # --- Properties ----------------------------------------------------------
    @property
    def access_token(self) -> str | None:
        return self._access_token

    @property
    def refresh_token(self) -> str | None:
        return self._refresh_token

    @property
    def account(self) -> dict[str, Any]:
        if not self._access_token:
            raise WaipuAuthError("Not authenticated")
        return decode_jwt(self._access_token)

    @property
    def user_handle(self) -> str:
        return str(self.account.get("userHandle", ""))

    @property
    def subscription(self) -> str:
        return str(
            self.account.get("userAssets", {})
            .get("account", {})
            .get("subscription", "")
        )

    # --- Auth ----------------------------------------------------------------
    def set_credentials(self, username: str, password: str) -> None:
        self._username = username
        self._password = password

    async def login(self, username: str, password: str) -> None:
        self.set_credentials(username, password)
        await self._password_grant()

    async def _password_grant(self) -> None:
        if not self._username or not self._password:
            raise WaipuAuthError("No credentials for password grant")
        await self._token_request(
            {
                "username": self._username,
                "password": self._password,
                "grant_type": "password",
                "waipu_device_id": self._device_id,
            }
        )

    async def _refresh_grant(self) -> None:
        if not self._refresh_token:
            raise WaipuAuthError("No refresh token")
        await self._token_request(
            {
                "refresh_token": self._refresh_token,
                "grant_type": "refresh_token",
                "waipu_device_id": self._device_id,
            }
        )

    async def _token_request(self, payload: dict[str, str]) -> None:
        headers = {
            "Authorization": CLIENT_BASIC_AUTH,
            "User-Agent": self._user_agent,
        }
        try:
            async with self._session.post(
                AUTH_URL, data=payload, headers=headers
            ) as resp:
                if resp.status in (400, 401):
                    body = await resp.text()
                    raise WaipuAuthError(f"Auth failed ({resp.status}): {body}")
                resp.raise_for_status()
                data = await resp.json()
        except aiohttp.ClientError as err:
            raise WaipuApiError(f"Auth request failed: {err}") from err

        new_access = data.get("access_token")
        new_refresh = data.get("refresh_token", self._refresh_token)
        if not new_access:
            raise WaipuAuthError("Auth response missing access_token")
        self._access_token = new_access
        self._refresh_token = new_refresh
        if self._on_token_change:
            await self._on_token_change(self._access_token, self._refresh_token)

    async def ensure_token(self) -> str:
        async with self._token_lock:
            if jwt_is_valid(self._access_token, self._refresh_threshold):
                return self._access_token  # type: ignore[return-value]
            if jwt_is_valid(self._refresh_token):
                try:
                    await self._refresh_grant()
                    return self._access_token  # type: ignore[return-value]
                except WaipuAuthError:
                    _LOGGER.warning(
                        "Refresh token rejected, falling back to password grant"
                    )
            await self._password_grant()
            return self._access_token  # type: ignore[return-value]

    # --- Request helpers -----------------------------------------------------
    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        auth: bool,
        accept: str | None = None,
        content_type: str | None = None,
        body: Any = None,
    ) -> Any:
        headers: dict[str, str] = {"User-Agent": self._user_agent}
        if auth:
            token = await self.ensure_token()
            headers["Authorization"] = f"Bearer {token}"
        if accept:
            headers["Accept"] = accept
        if content_type:
            headers["Content-Type"] = content_type

        data = json.dumps(body) if body is not None else None

        try:
            async with self._session.request(
                method, url, data=data, headers=headers
            ) as resp:
                if resp.status == 401:
                    raise WaipuAuthError(f"Unauthorized: {method} {url}")
                if resp.status == 403:
                    raise WaipuPermissionError(f"Forbidden: {method} {url}")
                resp.raise_for_status()
                if resp.status == 204:
                    return None
                # Read body always — waipu uses chunked transfer encoding on
                # most endpoints, so Content-Length is None even with data.
                text = await resp.text()
                if not text:
                    return None
                try:
                    return json.loads(text)
                except json.JSONDecodeError as err:
                    raise WaipuApiError(
                        f"{method} {url} returned non-JSON body: {text[:200]!r}"
                    ) from err
        except aiohttp.ClientError as err:
            raise WaipuApiError(f"{method} {url} failed: {err}") from err

    # --- Station catalog + user settings -------------------------------------
    async def get_station_catalog(self) -> dict[str, dict[str, Any]]:
        """Public catalog: id → {displayName, logoTemplateUrl, restrictions, …}."""
        data = await self._request_json("GET", STATION_CATALOG_URL, auth=False)
        out: dict[str, dict[str, Any]] = {}
        for s in (data or {}).get("stations", []):
            sid = s.get("id")
            if sid:
                out[sid] = s
        return out

    async def get_user_stations(self) -> list[dict[str, Any]]:
        """User-specific station list with userSettings, locked/omitted flags."""
        data = await self._request_json("GET", USER_STATIONS_URL, auth=True)
        return list(data or [])

    async def get_stations(self) -> list[Station]:
        """Merged view: only stations the user actually subscribed to."""
        catalog, user = await asyncio.gather(
            self.get_station_catalog(),
            self.get_user_stations(),
        )
        _LOGGER.info(
            "waipu stations: catalog=%d, user=%d (first user entry keys: %s)",
            len(catalog),
            len(user),
            sorted((user[0] or {}).keys()) if user else "n/a",
        )
        out: list[Station] = []
        for u in user:
            sid = u.get("stationId") or u.get("id")
            if not sid:
                continue
            cat = catalog.get(sid, {})
            settings = u.get("userSettings") or {}
            restrictions = cat.get("restrictions") or {}
            out.append(
                Station(
                    id=sid,
                    display_name=u.get("displayName") or cat.get("displayName") or sid,
                    description=cat.get("description"),
                    logo_template_url=cat.get("logoTemplateUrl"),
                    stream_qualities=tuple(cat.get("streamQualities") or ()),
                    recording_forbidden=bool(restrictions.get("recordingForbidden", False)),
                    favorite=bool(settings.get("favorite", False)),
                    visible=bool(settings.get("visible", True)),
                    locked=bool(u.get("locked", False)),
                    omitted=bool(u.get("omitted", False)),
                    stream_quality=str(u.get("streamQuality", "hd")),
                )
            )
        return out

    # --- EPG -----------------------------------------------------------------
    async def get_grid_slot(
        self,
        station_id: str,
        slot_start: datetime,
        *,
        cache_ttl: timedelta = timedelta(0),
    ) -> list[Program]:
        """Fetch one 4h grid slot, serving from cache when fresh enough.

        `cache_ttl` of 0 (the default) disables caching — always fetch
        fresh. Set from EPG_CACHE_TTL_MIN by the coordinator.
        """
        key = (station_id.lower(), slot_start)
        now = datetime.now(timezone.utc)
        cached = self._grid_slot_cache.get(key)
        if cache_ttl > timedelta(0) and cached and now - cached[0] < cache_ttl:
            return cached[1]

        url = GRID_SLOT_URL.format(
            station_id=station_id.lower(),
            slot=format_slot(slot_start),
        )
        try:
            data = await self._request_json("GET", url, auth=False)
        except WaipuApiError as err:
            _LOGGER.debug("Grid slot fetch failed for %s: %s", station_id, err)
            # Prefer serving stale cached data over dropping to empty on
            # a transient error.
            return cached[1] if cached else []

        programs = [_program_from_grid(p, station_id) for p in (data or []) if p.get("id")]
        if cache_ttl > timedelta(0):
            self._grid_slot_cache[key] = (now, programs)
        return programs

    def _prune_grid_slot_cache(self, now: datetime, *, max_age: timedelta = timedelta(days=1)) -> None:
        """Drop cache entries for slots that fell far enough into the past
        to never be requested again, so the cache doesn't grow forever."""
        cutoff = now - max_age
        stale = [key for key in self._grid_slot_cache if key[1] < cutoff]
        for key in stale:
            del self._grid_slot_cache[key]

    async def get_programs_in_window(
        self,
        station_ids: list[str],
        start: datetime,
        end: datetime,
        *,
        max_concurrent: int = 8,
        cache_ttl: timedelta = timedelta(0),
    ) -> dict[str, list[Program]]:
        """Fetch EPG for the given stations covering [start, end).

        `cache_ttl` of 0 (the default) disables per-slot caching.
        """
        if cache_ttl > timedelta(0):
            self._prune_grid_slot_cache(datetime.now(timezone.utc))
        slots = slots_covering(start, end)
        semaphore = asyncio.Semaphore(max_concurrent)
        out: dict[str, list[Program]] = {sid: [] for sid in station_ids}

        async def _fetch(sid: str, slot: datetime) -> tuple[str, list[Program]]:
            async with semaphore:
                programs = await self.get_grid_slot(sid, slot, cache_ttl=cache_ttl)
            return sid, programs

        tasks = [
            asyncio.create_task(_fetch(sid, slot))
            for sid in station_ids
            for slot in slots
        ]
        for fut in asyncio.as_completed(tasks):
            sid, programs = await fut
            out[sid].extend(programs)

        # Deduplicate + sort per station
        for sid, programs in out.items():
            seen: dict[str, Program] = {}
            for p in programs:
                seen[p.id] = p
            out[sid] = sorted(seen.values(), key=lambda p: p.start_time)
        return out

    async def get_program_detail(self, program_id: str) -> ProgramDetail | None:
        url = PROGRAM_DETAIL_URL.format(program_id=program_id)
        try:
            data = await self._request_json("GET", url, auth=False)
        except (WaipuApiError, TimeoutError) as err:
            _LOGGER.debug("Program detail fetch failed for %s: %s", program_id, err)
            return None
        if not data:
            return None
        return _program_detail_from_dict(data)

    async def get_program_details(
        self, program_ids: list[str], *, max_concurrent: int = 8
    ) -> dict[str, ProgramDetail]:
        """Fetch detail for several program ids concurrently.

        Ids that fail or return nothing are simply omitted from the result —
        detail is a nice-to-have, never worth failing the whole refresh over.
        """
        semaphore = asyncio.Semaphore(max_concurrent)

        async def _fetch(pid: str) -> tuple[str, ProgramDetail | None]:
            async with semaphore:
                detail = await self.get_program_detail(pid)
            return pid, detail

        out: dict[str, ProgramDetail] = {}
        tasks = [asyncio.create_task(_fetch(pid)) for pid in program_ids]
        for fut in asyncio.as_completed(tasks):
            pid, detail = await fut
            if detail:
                out[pid] = detail
        return out

    # --- Recordings ----------------------------------------------------------
    async def get_recordings(self) -> list[Recording]:
        """Every recording, one entry per episode.

        waipu's list is the grouped overview the app shows: a series comes
        as one entry (its newest episode plus totalEpisodeCount). Like the
        app opening such a group, fetch its episodes via `recordingGroup`.
        A group's episodes are fetched again only when its overview entry
        changed or after EPISODES_CACHE_TTL_SEC. If that fails, the group
        keeps the episodes fetched last time (or just its overview entry)."""
        try:
            overview = await self._recording_list()
        except WaipuPermissionError:
            return []
        now = time.monotonic()
        groups = {
            r.recording_group: (r.id, r.total_episode_count, r.new_episode_count)
            for r in overview
            if r.recording_group is not None and (r.total_episode_count or 0) > 1
        }
        # Forget series that are gone, so the cache can't grow.
        for group in set(self._episode_cache) - set(groups):
            del self._episode_cache[group]
        stale = [
            group
            for group, sig in groups.items()
            if (hit := self._episode_cache.get(group)) is None
            or hit[0] != sig
            or now - hit[1] > EPISODES_CACHE_TTL_SEC
        ]
        semaphore = asyncio.Semaphore(4)

        async def fetch(group: int) -> list[Recording]:
            async with semaphore:
                return await self._recording_list(recording_group=group)

        results = await asyncio.gather(*(fetch(g) for g in stale), return_exceptions=True)
        series_of = {r.recording_group: r.series_id for r in overview if r.recording_group in groups}
        for group, result in zip(stale, results):
            if isinstance(result, BaseException):
                if not isinstance(result, (WaipuError, TimeoutError)):
                    raise result
                _LOGGER.debug("Episodes of recording group %s unavailable: %s", group, result)
                # Keep what we had (the newest episode comes from the overview),
                # unless episodes were deleted since: then only the overview entry.
                hit = self._episode_cache.get(group)
                if hit and (hit[0][1] or 0) > (groups[group][1] or 0):
                    del self._episode_cache[group]
            elif result:
                # Every episode knows its group and series, so all lists group alike.
                episodes = [
                    replace(
                        r,
                        recording_group=group if r.recording_group is None else r.recording_group,
                        series_id=r.series_id or series_of.get(group),
                    )
                    for r in result
                ]
                self._episode_cache[group] = (groups[group], now, episodes)
        out: list[Recording] = []
        seen: set[str] = set()
        for rec in overview:
            hit = self._episode_cache.get(rec.recording_group) if rec.recording_group in groups else None
            for r in [rec, *hit[2]] if hit else [rec]:
                if r.id not in seen:
                    seen.add(r.id)
                    out.append(r)
        return out

    async def _recording_list(self, recording_group: int | None = None) -> list[Recording]:
        url = RECORDINGS_URL if recording_group is None else f"{RECORDINGS_URL}?recordingGroup={recording_group}"
        data = await self._request_json("GET", url, auth=True, accept=ACCEPT_RECORDINGS)
        if data is None:
            return []
        if not isinstance(data, list):
            raise WaipuApiError(f"GET {url} returned no list: {str(data)[:200]!r}")
        return [_recording_from_dict(r) for r in data if isinstance(r, dict) and r.get("id")]

    async def get_recording_summary(self) -> RecordingSummary:
        """How much recording time is left and how much is used."""
        data = await self._request_json(
            "GET", RECORDINGS_SUMMARY_URL, auth=True, accept=ACCEPT_RECORDING_SUMMARY
        )
        return _recording_summary_from_dict(data or {})

    async def create_recording(self, program_id: str, station_id: str) -> None:
        # station_id isn't part of the actual request body — verified
        # against the current waipu web bundle, which only ever sends
        # programId (+ an optional recordingGroup we don't use here). It
        # stayed in this method's signature since callers already resolve
        # it for other purposes (e.g. looking up the current program) and
        # it's harmless to keep passing through; sending it as a "stationId"
        # body field was simply wrong, just tolerated by the API as an
        # unknown extra property rather than rejected.
        await self._request_json(
            "POST",
            RECORDINGS_URL,
            auth=True,
            content_type=CONTENT_CREATE_RECORDING,
            body={"programId": program_id},
        )

    async def stop_recording(self, recording_id: str) -> None:
        """Stop an actively-recording (status RECORDING) recording early —
        keeps what's been captured so far as a shorter FINISHED recording,
        distinct from delete_recordings which discards it entirely."""
        url = RECORDINGS_STOP_URL.format(recording_id=recording_id)
        await self._request_json("POST", url, auth=True, accept=ACCEPT_RECORDING)

    async def delete_recordings(self, recording_ids: list[str]) -> None:
        if not recording_ids:
            return
        await self._request_json(
            "DELETE",
            RECORDINGS_URL,
            auth=True,
            content_type=CONTENT_DELETE_RECORDINGS,
            # Body key is "ids", not "recordingIds" (verified against the
            # current waipu web bundle — the previous "recordingIds" was
            # wrong and caused every delete_recording call to 404). No
            # Accept header on this call in the real client either.
            body={"ids": recording_ids},
        )

    # --- Serial (series) recordings — experimental ----------------------------
    async def create_serial_recording(
        self, station_id: str, title: str, series_id: str
    ) -> SerialRecording:
        """Record every future episode of a series, not just one airing."""
        data = await self._request_json(
            "POST",
            SERIALS_URL,
            auth=True,
            content_type=CONTENT_CREATE_SERIAL,
            accept=ACCEPT_SERIAL,
            body={
                "channel": station_id.upper(),
                "title": title,
                "seriesId": series_id,
            },
        )
        return _serial_recording_from_dict(data or {})

    async def get_serial_recordings(self) -> list[SerialRecording]:
        """The active series recording rules (id and channel only)."""
        data = await self._request_json("GET", SERIALS_URL, auth=True, accept=ACCEPT_SERIAL_LIST)
        return [_serial_recording_from_dict(s) for s in (data or []) if s.get("id") is not None]

    async def get_serial_recording(
        self, series_id: str, recordings: Iterable[Recording]
    ) -> SerialRecording | None:
        """The active series recording rule for `series_id`, or None.

        waipu dropped its by-series lookup (404 since about Nov 2026); like
        the app, match the active rules against the recordings they made.
        """
        rules = await self.get_serial_recordings()
        return serial_recording_for_series(series_id, recordings, rules)

    async def delete_serial_recording(
        self,
        serial_recording_id: str,
        *,
        delete_finished_recordings: bool = False,
        delete_running_recordings: bool = False,
    ) -> None:
        """Stop a series recording rule. Future episodes are always
        cancelled; already-finished/currently-recording episodes are only
        deleted if explicitly asked for."""
        await self._request_json(
            "POST",
            SERIALS_DELETE_URL,
            auth=True,
            content_type=CONTENT_DELETE_SERIAL,
            accept=ACCEPT_SERIAL_LIST,
            body={
                "serialRecordings": [
                    {
                        "id": serial_recording_id,
                        "deleteFutureRecordings": True,
                        "deleteFinishedRecordings": delete_finished_recordings,
                        "deleteRunningRecordings": delete_running_recordings,
                    }
                ]
            },
        )


def serial_recording_for_series(
    series_id: str, recordings: Iterable[Recording], rules: Iterable[SerialRecording]
) -> SerialRecording | None:
    """The rule among `rules` whose recordings (by recordingGroup) belong
    to `series_id`, or None — e.g. no rule, or none of its episodes has
    been scheduled yet."""
    active = {rule.id: rule for rule in rules}
    for rec in recordings:
        if rec.series_id != series_id or rec.recording_group is None:
            continue
        rule = active.get(str(rec.recording_group))
        if rule:
            return SerialRecording(id=rule.id, channel=rule.channel, series_id=series_id)
    return None


# --- Parsing helpers ---------------------------------------------------------
def _program_from_grid(data: dict[str, Any], station_id: str) -> Program:
    return Program(
        id=str(data["id"]),
        title=str(data.get("title", "")),
        start_time=_parse_dt(data["startTime"]),
        stop_time=_parse_dt(data["stopTime"]),
        station_id=station_id,
        episode_title=data.get("episodeTitle"),
        genre=data.get("genreDisplayName") or data.get("genre"),
        preview_image=fill_image_url(data.get("previewImage")),
        series_id=_as_str(data.get("seriesId")),
        recording_forbidden=bool(data.get("recordingForbidden", False)),
    )


def _program_detail_from_dict(data: dict[str, Any]) -> ProgramDetail:
    text = data.get("textContent") or {}
    rating = data.get("ageRating") or {}
    restrictions = data.get("restrictions") or {}
    return ProgramDetail(
        id=str(data["id"]),
        description=_as_str(text.get("descLong")) or _as_str(text.get("descShort")),
        parental_guidance=_as_str(rating.get("parentalGuidance")),
        pin_required=bool(rating.get("pinRequired", False)),
        rerun=bool(data.get("rerun", False)),
        pause_forbidden=bool(restrictions.get("pauseForbidden", False)),
        seeking_forbidden=bool(restrictions.get("seekingForbidden", False)),
        instant_restart_forbidden=bool(restrictions.get("instantRestartForbidden", False)),
    )


def _recording_from_dict(data: dict[str, Any]) -> Recording:
    return Recording(
        id=str(data["id"]),
        program_id=_as_str(data.get("programId")),
        station_id=str(data.get("stationId", "")),
        station_display=_as_str(data.get("stationDisplay")),
        title=str(data.get("title", "")),
        status=str(data.get("status", "")),
        recording_start_time=_parse_optional_dt(data.get("recordingStartTime")),
        epg_start_time=_parse_optional_dt(data.get("epgStartTime")),
        duration_seconds=int(data.get("durationSeconds", 0)),
        genre=_as_str(data.get("genreDisplayName")),
        preview_image=fill_image_url(data.get("previewImage")),
        episode_title=_as_str(data.get("episodeTitle")),
        season=_as_str(data.get("season")),
        episode=_as_str(data.get("episode")),
        series_id=_as_str(data.get("seriesId")),
        position_percentage=int(data.get("positionPercentage", 0)),
        fully_watched=bool(data.get("fullyWatched", False)),
        partially_watched=bool(data.get("partiallyWatched", False)),
        is_new=bool(data.get("isNew", False)),
        locked=bool(data.get("locked", False)),
        recording_group=data.get("recordingGroup"),
        total_episode_count=data.get("totalEpisodeCount"),
        new_episode_count=data.get("newEpisodeCount"),
    )


def _recording_summary_from_dict(data: dict[str, Any]) -> RecordingSummary:
    def number(key: str, kind: type) -> Any:
        value = data.get(key)
        try:
            return kind(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    return RecordingSummary(
        available_hours=number("availableRecordingHours", float),
        finished_seconds=number("finishedRecordingsSeconds", int),
        finished_count=number("numberOfFinishedRecordings", int),
        lost_count=number("numberOfLostRecordings", int),
    )


def _serial_recording_from_dict(data: dict[str, Any]) -> SerialRecording:
    return SerialRecording(
        id=str(data["id"]),
        channel=_as_str(data.get("channel")),
        title=_as_str(data.get("title")),
        series_id=_as_str(data.get("seriesId")),
    )


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _parse_dt(value: str) -> datetime:
    s = value.replace("Z", "+00:00")
    # waipu uses "+0100" without colon for recordings, "+02:00" / "Z" for grid
    if len(s) >= 5 and s[-5] in ("+", "-") and s[-3] != ":":
        s = s[:-2] + ":" + s[-2:]
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as err:
        raise WaipuApiError(f"Cannot parse datetime: {value}") from err
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_optional_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return _parse_dt(str(value))
    except WaipuApiError:
        return None


# encoded for the auth_url helper export; kept for backwards compat with
# code that might still import it
__all__ = [
    "WaipuClient",
    "WaipuError",
    "WaipuAuthError",
    "WaipuApiError",
    "WaipuPermissionError",
    "Station",
    "Program",
    "ProgramDetail",
    "Recording",
    "SerialRecording",
    "decode_jwt",
    "jwt_is_valid",
]
