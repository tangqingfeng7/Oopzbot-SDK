"""语音频道列表的缓存与失效。"""

from __future__ import annotations

import json
from unittest import IsolatedAsyncioTestCase

from oopz_sdk import OopzBot
from oopz_sdk.testing.factories import make_config


class ChannelCacheTest(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.bot = OopzBot(make_config())
        self.voice_ids = ["v1"]
        self.channel_requests = 0
        self.queried: list[list[str]] = []
        self.bot.rest.transport.request_data = self._request_data

    async def _request_data(self, method, path, *, params=None, body=None):
        if path.endswith("/detail/v1/channels"):
            self.channel_requests += 1
            channels = [{"id": "t1", "type": "TEXT"}] + [{"id": item, "type": "VOICE"} for item in self.voice_ids]
            return [{"id": "g", "name": "group", "channels": channels}]
        if path.endswith("/membersByChannels"):
            self.queried.append(body["channels"])
            return {"channelMembers": {}}
        if path.endswith("/channel/v1/create"):
            self.voice_ids.append("v2")
            return {"id": "v2", "name": body["name"], "type": body["type"]}
        if path.endswith("/channel/v1/delete"):
            self.voice_ids.remove(params["channel"])
            return True
        raise AssertionError(f"unexpected request: {method} {path}")

    async def _query(self) -> list[str]:
        await self.bot.channels.get_voice_channel_members("a")
        return self.queried[-1]

    async def test_member_queries_reuse_channel_list(self) -> None:
        assert await self._query() == ["v1"]
        assert await self._query() == ["v1"]
        assert self.channel_requests == 1

    async def test_channel_events_refresh_voice_channels(self) -> None:
        assert await self._query() == ["v1"]
        for event, voice_ids in ((64, ["v1", "v2"]), (15, ["v2"])):
            self.voice_ids = voice_ids
            await self.bot._handle_ws_message(json.dumps({"event": event, "body": {"area": "a", "channel": "x"}}))
            assert await self._query() == voice_ids

    async def test_own_changes_refresh_voice_channels_without_events(self) -> None:
        assert await self._query() == ["v1"]
        await self.bot.channels.create_channel("a", "new", "g", "VOICE")
        assert await self._query() == ["v1", "v2"]
        await self.bot.channels.delete_channel("a", "v1")
        assert await self._query() == ["v2"]

    async def test_get_area_channels_always_requests(self) -> None:
        await self.bot.areas.get_area_channels("a")
        await self.bot.areas.get_area_channels("a")
        assert self.channel_requests == 2
        assert await self._query() == ["v1"]
        assert self.channel_requests == 2
