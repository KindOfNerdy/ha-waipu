"""Exact wire-format regression tests for every write call in api.py —
verified 2026-09-07 against the current waipu web bundle (play.waipu.tv).
Caught two real bugs this way: delete_recordings sent 'recordingIds'
instead of the required 'ids' (causing every waipu.delete_recording call
to 404), and create_recording sent a bogus 'stationId' field the real
API never uses (harmless, but wrong)."""
import asyncio
from unittest.mock import AsyncMock

from .helpers import api


def _client() -> "api.WaipuClient":
    # Session is never touched — _request_json is mocked out below, so a
    # placeholder is fine.
    return api.WaipuClient(session=object(), device_id="device-1")


def _call_kwargs(mock: AsyncMock) -> dict:
    _, kwargs = mock.call_args
    return kwargs


class TestDeleteRecordingsBody:
    def test_body_uses_ids_key(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(client.delete_recordings(["123", "456"]))
        kwargs = _call_kwargs(client._request_json)
        assert kwargs["body"] == {"ids": ["123", "456"]}

    def test_empty_list_short_circuits_without_a_request(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(client.delete_recordings([]))
        client._request_json.assert_not_awaited()

    def test_method_and_url(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(client.delete_recordings(["123"]))
        args, _ = client._request_json.call_args
        assert args[0] == "DELETE"
        assert args[1] == api.RECORDINGS_URL


class TestCreateRecordingBody:
    def test_body_has_only_program_id(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(client.create_recording("prog-1", "ard"))
        kwargs = _call_kwargs(client._request_json)
        assert kwargs["body"] == {"programId": "prog-1"}


class TestStopRecordingRequest:
    def test_no_body_posts_to_stop_url(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(client.stop_recording("rec-1"))
        args, kwargs = client._request_json.call_args
        assert args[0] == "POST"
        assert args[1] == "https://recording.waipu.tv/api/recordings/rec-1/stop"
        assert "body" not in kwargs or kwargs["body"] is None


class TestCreateSerialRecordingBody:
    def test_body_shape(self):
        client = _client()
        client._request_json = AsyncMock(return_value={"id": "serial-1"})
        asyncio.run(client.create_serial_recording("ard", "Tatort", "104121"))
        kwargs = _call_kwargs(client._request_json)
        assert kwargs["body"] == {"channel": "ARD", "title": "Tatort", "seriesId": "104121"}
        assert kwargs["content_type"] == api.CONTENT_CREATE_SERIAL
        assert kwargs["accept"] == api.ACCEPT_SERIAL


class TestDeleteSerialRecordingBody:
    def test_body_shape_defaults(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(client.delete_serial_recording("serial-1"))
        kwargs = _call_kwargs(client._request_json)
        assert kwargs["body"] == {
            "serialRecordings": [
                {
                    "id": "serial-1",
                    "deleteFutureRecordings": True,
                    "deleteFinishedRecordings": False,
                    "deleteRunningRecordings": False,
                }
            ]
        }

    def test_body_shape_with_toggles(self):
        client = _client()
        client._request_json = AsyncMock(return_value=None)
        asyncio.run(
            client.delete_serial_recording(
                "serial-1", delete_finished_recordings=True, delete_running_recordings=True
            )
        )
        kwargs = _call_kwargs(client._request_json)
        rule = kwargs["body"]["serialRecordings"][0]
        assert rule["deleteFinishedRecordings"] is True
        assert rule["deleteRunningRecordings"] is True
        assert rule["deleteFutureRecordings"] is True  # always true, no toggle for it


def _rec(rid: str, group: int | None = None, total: int | None = None, **extra) -> dict:
    data = {"id": rid, "title": "Show", "status": "FINISHED", **extra}
    if group is not None:
        data["recordingGroup"] = group
    if total is not None:
        data["totalEpisodeCount"] = total
    return data


class TestGetRecordingsExpandsSeries:
    """waipu's list is grouped: a series is one entry (its newest episode).
    get_recordings fetches the episodes of each such group, like the app."""

    def _client_with(self, overview, groups):
        client = _client()

        async def request(method, url, **kwargs):
            assert method == "GET"
            assert kwargs["accept"] == api.ACCEPT_RECORDINGS
            if url == api.RECORDINGS_URL:
                return overview
            group = int(url.split("recordingGroup=")[1])
            result = groups[group]
            if isinstance(result, Exception):
                raise result
            return result

        client._request_json = AsyncMock(side_effect=request)
        return client

    def test_series_entry_is_replaced_by_its_episodes_in_place(self):
        client = self._client_with(
            [_rec("single"), _rec("ep3", group=7, total=3), _rec("other")],
            {7: [_rec("ep3", group=7), _rec("ep2", group=7), _rec("ep1", group=7)]},
        )
        recs = asyncio.run(client.get_recordings())
        assert [r.id for r in recs] == ["single", "ep3", "ep2", "ep1", "other"]
        assert {r.recording_group for r in recs[1:4]} == {7}

    def test_single_recordings_need_no_extra_request(self):
        client = self._client_with([_rec("a", group=1, total=1), _rec("b")], {})
        recs = asyncio.run(client.get_recordings())
        assert [r.id for r in recs] == ["a", "b"]
        assert client._request_json.await_count == 1

    def test_episodes_without_group_field_get_it(self):
        client = self._client_with([_rec("ep2", group=9, total=2)], {9: [_rec("ep2"), _rec("ep1")]})
        recs = asyncio.run(client.get_recordings())
        assert [(r.id, r.recording_group) for r in recs] == [("ep2", 9), ("ep1", 9)]

    def test_failed_group_keeps_its_overview_entry(self):
        client = self._client_with(
            [_rec("ep2", group=9, total=2), _rec("x")], {9: api.WaipuApiError("boom")}
        )
        recs = asyncio.run(client.get_recordings())
        assert [r.id for r in recs] == ["ep2", "x"]

    def test_no_permission_means_no_recordings(self):
        client = _client()
        client._request_json = AsyncMock(side_effect=api.WaipuPermissionError("nope"))
        assert asyncio.run(client.get_recordings()) == []

    def test_non_list_answer_falls_back_to_overview_entry(self):
        client = self._client_with([_rec("ep2", group=9, total=2)], {9: {"message": "nope"}})
        recs = asyncio.run(client.get_recordings())
        assert [r.id for r in recs] == ["ep2"]

    def test_timeout_falls_back_to_overview_entry(self):
        client = self._client_with([_rec("ep2", group=9, total=2)], {9: TimeoutError()})
        recs = asyncio.run(client.get_recordings())
        assert [r.id for r in recs] == ["ep2"]


class TestEpisodeCache:
    """A series' episodes are fetched again only when its overview entry
    changes (or after EPISODES_CACHE_TTL_SEC)."""

    def _run(self, client, overview, groups):
        calls = []

        async def request(method, url, **kwargs):
            calls.append(url)
            if url == api.RECORDINGS_URL:
                return overview
            result = groups[int(url.split("recordingGroup=")[1])]
            if isinstance(result, Exception):
                raise result
            return result

        client._request_json = AsyncMock(side_effect=request)
        recs = asyncio.run(client.get_recordings())
        return [r.id for r in recs], len(calls) - 1

    def test_unchanged_series_is_not_fetched_again(self):
        client = _client()
        eps = {7: [_rec("e2", group=7), _rec("e1", group=7)]}
        overview = [_rec("e2", group=7, total=2)]
        assert self._run(client, overview, eps) == (["e2", "e1"], 1)
        assert self._run(client, overview, eps) == (["e2", "e1"], 0)

    def test_changed_series_is_fetched_again(self):
        client = _client()
        self._run(client, [_rec("e2", group=7, total=2)], {7: [_rec("e2", group=7), _rec("e1", group=7)]})
        eps = {7: [_rec("e3", group=7), _rec("e2", group=7), _rec("e1", group=7)]}
        assert self._run(client, [_rec("e3", group=7, total=3)], eps) == (["e3", "e2", "e1"], 1)

    def test_expired_series_is_fetched_again(self):
        client = _client()
        eps = {7: [_rec("e2", group=7), _rec("e1", group=7)]}
        overview = [_rec("e2", group=7, total=2)]
        self._run(client, overview, eps)
        sig, fetched_at, cached = client._episode_cache[7]
        client._episode_cache[7] = (sig, fetched_at - api.EPISODES_CACHE_TTL_SEC - 1, cached)
        assert self._run(client, overview, eps)[1] == 1

    def test_failure_keeps_last_episodes_plus_the_new_one(self):
        client = _client()
        self._run(client, [_rec("e2", group=7, total=2)], {7: [_rec("e2", group=7), _rec("e1", group=7)]})
        ids, fetched = self._run(client, [_rec("e3", group=7, total=3)], {7: api.WaipuApiError("boom")})
        assert (ids, fetched) == (["e3", "e2", "e1"], 1)

    def test_gone_series_leaves_the_cache(self):
        client = _client()
        self._run(client, [_rec("e2", group=7, total=2)], {7: [_rec("e2", group=7), _rec("e1", group=7)]})
        self._run(client, [_rec("x")], {})
        assert client._episode_cache == {}

    def test_shrunk_series_that_fails_drops_deleted_episodes(self):
        client = _client()
        three = {7: [_rec("e3", group=7), _rec("e2", group=7), _rec("e1", group=7)]}
        self._run(client, [_rec("e3", group=7, total=3)], three)
        ids, _ = self._run(client, [_rec("e3", group=7, total=2)], {7: api.WaipuApiError("boom")})
        assert ids == ["e3"]

    def test_episodes_inherit_the_series_id_of_their_group(self):
        client = _client()
        ids, _ = self._run(
            client,
            [_rec("e2", group=7, total=2, seriesId="S1")],
            {7: [_rec("e2", group=7, seriesId="S1"), _rec("e1", group=7)]},
        )
        assert {r.series_id for r in client._episode_cache[7][2]} == {"S1"}
