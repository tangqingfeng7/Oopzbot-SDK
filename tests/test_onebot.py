import asyncio
import base64
import json
import socket
import tempfile
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from urllib.request import url2pathname

from aiohttp import ClientSession, WSMsgType, web
from aiohttp.test_utils import TestServer
from PIL import Image as PillowImage

from oopz_sdk import ImageAttachment, OneBotV12Config, OopzApiError, OopzAuthError, OopzBot, __version__
from oopz_sdk.adapters.onebot.v11.adapter import OneBotV11Adapter
from oopz_sdk.adapters.onebot.v11.event import to_v11_event
from oopz_sdk.adapters.onebot.v11.message import from_v11_message, to_v11_message
from oopz_sdk.adapters.onebot.v11.server import OneBotV11Server
from oopz_sdk.adapters.onebot.v11.types import (
    IdStore, make_group_source, make_self_source, make_user_source, parse_message_source,
)
from oopz_sdk.adapters.onebot.v12.adapter import OneBotV12Adapter
from oopz_sdk.adapters.onebot.v12.message import from_onebot_message, to_onebot_message
from oopz_sdk.adapters.onebot.v12.server import OneBotV12Server, OneBotV12ServerConfig
from oopz_sdk.adapters.onebot.v12.types import MessageRecord, MessageStore
from oopz_sdk.adapters.onebot.v11.types import parse_oopz_timestamp as v11_timestamp
from oopz_sdk.adapters.onebot.v12.types import parse_oopz_timestamp as v12_timestamp
from oopz_sdk.client.ws import CloseInfo
from oopz_sdk.models import Message, MessageEvent, OperationResult, Profile, UserInfo
from oopz_sdk.models.event import Event, FriendRequestEvent, MessageDeleteEvent
from oopz_sdk.models.segment import Image, Mention, MentionAll
from oopz_sdk.testing.factories import make_config


IMAGE_FORMATS = (
    (to_v11_message, from_v11_message, "file"),
    (to_onebot_message, lambda message: from_onebot_message(message).parts, "file_id"),
)


class OneBotTest(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bot = OopzBot(make_config())
        self.v11 = OneBotV11Adapter(self.bot, "me", db_path=self.root / "v11.sqlite3")
        self.v12 = OneBotV12Adapter(self.bot, "me", db_path=self.root / "v12.sqlite3")

    async def test_local_file_uri_and_cq_reuse_uploaded_image(self) -> None:
        path = self.root / "test image.png"
        PillowImage.new("RGB", (12, 8)).save(path)
        assert Path(from_v11_message(f"[CQ:image,file={path.as_uri()}]")[0].file) == path
        for _, parse, key in IMAGE_FORMATS:
            segment, = parse([{"type": "image", "data": {key: str(path)}}])
            assert Path(segment.file) == path
        media = self.bot.media
        media._request_data = AsyncMock(return_value={
            "file": "/im/a.png", "url": "https://example.test/a.png", "signedUrl": "https://example.test/upload",
        })
        media.transport.request_raw = AsyncMock(return_value=SimpleNamespace(status_code=200))
        request = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m", "timestamp": "1"})
        group = {"group_id": 1, "oopz_area_id": "a", "oopz_channel_id": "c"}
        array = [{"type": "image", "data": {"file": path.as_uri()}}]
        for message in (array, "[CQ:image,file=/im/a.png]"):
            await self.v11.send_group_msg({**group, "message": message})
            payload = request.await_args.kwargs["body"]["message"]
            assert "![IMAGEw12h8](/im/a.png)" in payload["text"]
            assert payload["attachments"][0]["url"] == "https://example.test/a.png"
        assert [call.args[0] for call in media.transport.request_raw.await_args_list] == ["PUT"]

    def test_local_paths_and_null_image_fields(self) -> None:
        for _, parse, key in IMAGE_FORMATS:
            for path in ("D:/test.png", "../test.png", r"..\test.png", r"D:\test.png"):
                image, = parse([{"type": "image", "data": {key: path}}])
                assert image.file == path and not image.file_key
            image, = parse([{"type": "image", "data": {
                key: "file://localhost/D:/test%20image.png", "width": None, "height": None,
                "file_size": None, "display_name": None, "preview_file_key": None, "hash": None,
            }}])
            assert image == Image(file=url2pathname("/D:/test%20image.png"))

    def test_image_source_format_and_protocol_priority(self) -> None:
        encoded = base64.b64encode(b"image bytes").decode()
        for _, parse, key in IMAGE_FORMATS:
            def picture(data):
                return parse([{"type": "image", "data": data}])[0]

            assert picture({key: "base64://" + encoded}).file == b"image bytes"
            with self.assertRaises(ValueError):
                picture({key: "base64://README.md"})
            local = picture({key: "D:/cover.png", "url": "https://example.test/remote.png"})
            assert local.file == "D:/cover.png" and not local.file_key and not local.url
            both = {"file": "/im/11.png", "file_id": "/im/12.png", "url": "https://example.test/image"}
            assert picture(both).file_key == both[key]
            assert picture({key: "   ", "url": " " + both["url"] + " "}) == Image(url=both["url"])
            with self.assertRaises(ValueError):
                picture({key: " ", "url": " "})

    def test_onebot_timestamps_share_units(self) -> None:
        for value in ("1700000000", "1700000000123", "1700000000123000"):
            assert v11_timestamp(value) == 1700000000
            assert v12_timestamp(value) == (1700000000.0 if len(value) == 10 else 1700000000.123)

    def test_relative_image_path_without_dot_prefix(self) -> None:
        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = Path(directory) / "cover art.png"
            path.touch()
            relative = str(path.resolve().relative_to(Path.cwd().resolve()))
            for _, parse, key in IMAGE_FORMATS:
                for url in ("", "https://example.test/cover.png"):
                    image, = parse([{"type": "image", "data": {key: relative, "url": url}}])
                    assert image.file == relative and not image.file_key and not image.url

    async def test_uploaded_image_takes_priority_over_local_file(self) -> None:
        path = self.root / "deleted.png"
        image = Image(path, file_key="/im/a.png", url="https://example.test/a.png", width=24, height=12)
        self.bot.media.transport.request_raw = AsyncMock()
        for segment in (image, Image(file_key=image.file_key)):
            text, attachments = await self.bot.messages._prepare_message_content(segment)
            assert text == "![IMAGEw24h12](/im/a.png)"
            assert attachments[0]["url"] == image.url
        assert image.file == path
        self.bot.media.transport.request_raw.assert_not_awaited()

    async def test_v12_reuses_image_from_history_by_file_id(self) -> None:
        attachment = ImageAttachment.from_manually(
            file_key="/im/a.png", url="https://example.test/a.png", width=24, height=12,
        )
        self.bot.messages._request_data = AsyncMock(return_value={
            "messages": [{"messageId": "m", "attachments": [attachment.to_payload()]}],
        })
        await self.bot.messages.get_channel_messages("a", "c")
        image = from_onebot_message([{"type": "image", "data": {"file_id": "/im/a.png"}}])
        text, attachments = await self.bot.messages._prepare_message_content(*image.parts)
        assert "![IMAGEw24h12](/im/a.png)" in text
        assert attachments[0]["url"] == attachment.url

    async def test_repeated_image_is_available_for_five_minutes_after_last_receipt(self) -> None:
        image = ImageAttachment.from_manually(
            file_key="/im/a.png", url="https://example.test/a.png", width=24, height=12,
        )
        for now in (1000, 1260):
            with patch("oopz_sdk.state.store.time.time", return_value=now):
                self.bot.media.remember_images(Message(attachments=[image]))
        with patch("oopz_sdk.state.store.time.time", return_value=1320):
            result = await self.bot.media.prepare_image(Image(file_key=image.file_key))
            assert result.to_attachment() == image
        with patch("oopz_sdk.state.store.time.time", return_value=1561):
            with self.assertRaisesRegex(ValueError, "Unknown image"):
                await self.bot.media.prepare_image(Image(file_key=image.file_key))

    async def test_key_only_send_fills_dimensions_without_extending_image_expiry(self) -> None:
        path = self.root / "cover.png"
        PillowImage.new("RGB", (32, 16)).save(path)
        media = self.bot.media
        media._download_image = AsyncMock(return_value=path.read_bytes())
        self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        key = "/im/cover.png"
        received = ImageAttachment.from_manually(file_key=key, url="https://example.test/cover.png")
        with patch("oopz_sdk.state.store.time.time", return_value=1000):
            media.remember_images(Message(attachments=[received]))
        with patch("oopz_sdk.state.store.time.time", return_value=1260):
            await self.bot.messages.send_message(Image(file_key=key), area="a", channel="c")
            image = await media.prepare_image(Image(file_key=key))
            assert (image.width, image.height) == (32, 16)
            media._download_image.assert_awaited_once_with(received.url)
        with patch("oopz_sdk.state.store.time.time", return_value=1301):
            with self.assertRaisesRegex(ValueError, "Unknown image"):
                await media.prepare_image(Image(file_key=key))

    async def test_dimension_lookup_keeps_newer_signed_url(self) -> None:
        path = self.root / "cover.png"
        PillowImage.new("RGB", (32, 16)).save(path)
        key = "/im/cover.png"
        media = self.bot.media
        first = "https://example.test/first.png"
        newer = ImageAttachment.from_manually(
            file_key=key, url="https://example.test/new.png", display_name="new.png", preview_file_key="/im/preview",
        )

        async def download(url):
            assert url == first
            media.remember_images(Message(attachments=[newer]))
            return path.read_bytes()

        for cached, supplied in (("", first), (first, ""), ("https://example.test/old.png", first)):
            with self.subTest(cached=cached, supplied=supplied):
                media.images.clear()
                if cached:
                    media.remember_images(Message(attachments=[
                        ImageAttachment.from_manually(file_key=key, url=cached),
                    ]))
                media._download_image = AsyncMock(side_effect=download)
                current = await media.prepare_image(Image(file_key=key, url=supplied))
                assert current.url == newer.url and current.display_name == newer.display_name
                assert current.preview_file_key == newer.preview_file_key
                assert (current.width, current.height) == (32, 16)
                assert await media.prepare_image(Image(file_key=key)) == current
                media._download_image.assert_awaited_once_with(first)

    async def test_dimension_lookup_preserves_newer_complete_attachment(self) -> None:
        path = self.root / "cover.png"
        PillowImage.new("RGB", (32, 16)).save(path)
        media = self.bot.media
        key = "/im/cover.png"
        newer = ImageAttachment.from_manually(
            file_key=key, url="https://example.test/new.png", width=16, height=8, display_name="new.png",
        )

        async def download(url):
            media.remember_images(Message(attachments=[newer]))
            return path.read_bytes()

        media._download_image = download
        image = await media.prepare_image(Image(file_key=key, url="https://example.test/first.png"))
        assert image.url == newer.url
        assert (image.width, image.height) == (16, 8)
        assert await media.prepare_image(Image(file_key=key)) == image

    async def test_forwarded_gif_preserves_metadata_and_cached_copy(self) -> None:
        gif = ImageAttachment.from_manually(
            file_key="/im/a.gif", url="https://example.test/a.gif", width=12, height=8,
            file_size=1234, animated=True, display_name="a.gif", preview_file_key="/im/preview.png",
        )
        message = Message.from_api({"text": "![IMAGEw12h8](/im/a.gif)", "attachments": [gif.to_payload()]})
        for export, parse, _ in IMAGE_FORMATS:
            parts = parse(export(message))
            client = OopzBot(make_config())
            _, attachments = await client.messages._prepare_message_content(*parts)
            assert attachments == [gif.to_payload()]
            updated = Image(file_key=gif.file_key, url=gif.url + "?new", width=12, height=8)
            for img in (updated, Image(file_key=gif.file_key)):
                _, attachments = await client.messages._prepare_message_content(img)
                assert attachments == [{**gif.to_payload(), "url": updated.url}]

    async def test_history_refresh_preserves_gif_fields_for_both_adapters(self) -> None:
        gif = ImageAttachment.from_manually(
            file_key="/im/a.gif", url="https://example.test/a.gif", width=12, height=8,
            file_size=1234, animated=True, display_name="a.gif", preview_file_key="/im/preview.png",
        )
        url = gif.url + "?new"
        self.bot.media.remember_images(Message.from_api({"attachments": [gif.to_payload()]}))
        self.bot.messages._request_data = AsyncMock(return_value={"messages": [{
            "text": "![IMAGEw12h8](/im/a.gif)",
            "attachments": [{"attachmentType": "IMAGE", "fileKey": gif.file_key, "url": url}],
        }]})
        message, = await self.bot.messages.get_channel_messages("a", "c")
        for export, parse, key in IMAGE_FORMATS:
            forwarded, = parse(export(message))
            assert forwarded.to_attachment().to_payload() == {**gif.to_payload(), "url": url}
            parts = parse([{"type": "image", "data": {key: gif.file_key}}])
            _, attachments = await self.bot.messages._prepare_message_content(*parts)
            assert attachments == [{**gif.to_payload(), "url": url}]

    async def test_v11_mentions_are_resolved_once(self) -> None:
        user_id = self.v11.ids.createId(make_user_source("peer")).number
        req = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        with patch.object(self.v11, "_resolve_user_id", wraps=self.v11._resolve_user_id) as resolve:
            await self.v11.send_group_msg({
                "group_id": 1, "area": "a", "channel_id": "c", "message": f"[CQ:at,qq={user_id}][CQ:at,qq=all]",
            })
            resolve.assert_called_once_with(str(user_id))
        message = req.await_args.kwargs["body"]["message"]
        assert message["isMentionAll"] and [item["person"] for item in message["mentionList"]] == ["peer"]

    def test_v11_cq_and_array_preserve_mentions_and_literal_text(self) -> None:
        cq = from_v11_message("a[CQ:at,qq=123][CQ:other,x=y][CQ:at,qq=all]b")
        array = from_v11_message([
            {"type": "text", "data": {"text": "a"}},
            {"type": "at", "data": {"qq": 123}},
            {"type": "text", "data": {"text": "[CQ:other,x=y]"}},
            {"type": "at", "data": {"qq": "all"}},
            {"type": "text", "data": {"text": "b"}},
        ])
        assert cq == array == ["a", Mention("123"), "[CQ:other,x=y]", MentionAll(), "b"]

    def test_v11_cq_unescapes_text_once_without_reparsing_it(self) -> None:
        text = "&#91;CQ:at,qq=all&#93; &amp; &amp;#91;"
        assert from_v11_message(text + "[CQ:at,qq=123]&#91;1&#93;") == [
            "[CQ:at,qq=all] & &#91;", Mention("123"), "[1]",
        ]
        assert from_v11_message([{"type": "text", "data": {"text": text}}]) == [text]

    async def test_v11_get_msg_keeps_literal_cq_text_without_echo(self) -> None:
        request = self.bot.messages._request_data = AsyncMock(side_effect=[
            {"sessionId": "s"}, {"messageId": "p"}, {"messageId": "g"},
        ])
        text = "[CQ:at,qq=all] &amp; &#91;"
        for destination in ({"user_id": self.v11.ids.user_id("peer")}, {"group_id": 1, "area": "a", "channel_id": "c"}):
            sent = await self.v11.send_msg({**destination, "message": text, "auto_escape": True})
            body = request.await_args.kwargs["body"]["message"]
            assert body["text"] == text and not body["isMentionAll"]
            result = await self.v11.get_msg(sent)
            assert result["message"] == [{"type": "text", "data": {"text": text}}]

    async def test_v11_get_msg_requires_stored_segments(self) -> None:
        for raw in ({}, {"message": "[CQ:at,qq=all]"}):
            self.v11.store.save(MessageRecord("123", "m", "group", area="a", channel="c", raw=raw))
            result = await self.v11.call_action("get_msg", {"message_id": 123})
            assert result["retcode"] == 1400
            assert "content unavailable" in result["message"]

    async def test_v11_bad_escape_flag_cannot_turn_text_into_a_mention(self) -> None:
        request = self.bot.messages._request_data = AsyncMock()
        for value in ("tru", [], 1.5):
            response = await self.v11.call_action("send_group_msg", {
                "group_id": 1, "area": "a", "channel_id": "c",
                "message": "[CQ:at,qq=all]", "auto_escape": value,
            })
            assert response["retcode"] == 1400 and "auto_escape" in response["message"]
        request.assert_not_awaited()
        event = {"message_type": "group", "group_id": 5, "user_id": 7}
        for key in ("auto_escape", "at_sender"):
            with self.assertRaisesRegex(ValueError, key):
                list(OneBotV11Server._quick_actions(event, json.dumps({"reply": "[CQ:at,qq=all]", key: "tru"})))

    async def test_image_with_signed_url_and_no_dimensions(self) -> None:
        path = self.root / "cover.png"
        PillowImage.new("RGB", (32, 16)).save(path)
        self.bot.media._download_image = AsyncMock(return_value=path.read_bytes())
        key = "/im/cover.png"
        url = "https://example.test/cover.png?size=[32,16]&sign=image"
        parts = from_v11_message(
            f"[CQ:image,file={key},url=https://example.test/cover.png?size=&#91;32&#44;16&#93;&amp;sign=image]"
        )
        text, attachments = await self.bot.messages._prepare_message_content(*parts)
        assert text == f"![IMAGEw32h16]({key})"
        assert attachments[0]["url"] == url
        self.bot.media._download_image.assert_awaited_once_with(url)

        for data in ({"file_id": key, "url": "https://example.test/cover.png?sign=new"}, {"file_id": key}):
            image = from_onebot_message([{"type": "image", "data": data}])
            _, attachments = await self.bot.messages._prepare_message_content(*image.parts)
            assert attachments[0]["url"] == "https://example.test/cover.png?sign=new"
        self.bot.media._download_image.assert_awaited_once()

    async def test_download_isolated_from_gateway_and_only_caches_success(self) -> None:
        path = self.root / "image.png"
        PillowImage.new("RGB", (16, 8)).save(path)
        received = []

        async def download(request):
            received.append(request.headers)
            if request.path == "/missing":
                raise web.HTTPNotFound()
            return web.Response(body=b"bad" if request.path == "/bad" else path.read_bytes())

        app = web.Application()
        app.router.add_get("/{name}", download)
        media = self.bot.media
        media.transport.headers.update({"Cookie": "test=1", "X-Gateway": "test"})
        async with TestServer(app) as target:
            for name, error in (("missing", OopzApiError), ("bad", OSError)):
                with self.assertRaises(error):
                    await media.resolve_image(Image(file_key="/im/x", url=str(target.make_url("/" + name))))
                with self.assertRaisesRegex(ValueError, "Unknown image"):
                    await media.resolve_image(Image(file_key="/im/x"))
            url = str(target.make_url("/image"))
            result = await media.resolve_image(Image(file_key="/im/x", url=url, width=-1, height=1))
            assert (result.width, result.height) == (16, 8)
            assert await media.resolve_image(Image(file_key="/im/x")) == result
            assert (await media.resolve_image(Image(url=url))).file == path.read_bytes()
        assert len(received) == 4
        assert all("Cookie" not in headers and "X-Gateway" not in headers for headers in received)

    def test_reference_skips_malformed_attachments(self) -> None:
        media = self.bot.media
        for items in (123, [None, "bad", {"attachmentType": "image", "fileKey": "/im/x", "url": "url"}]):
            media.remember_images(Message(referenceMessage={"attachments": items}))
        assert media.images.get("/im/x").url == "url"

    async def test_v11_login_id_resolves_to_oopz_user(self) -> None:
        profile = Profile(name="bot", uid=self.bot.config.person_uid)
        self.bot.person.get_self_detail = AsyncMock(return_value=profile)
        self.bot.person.get_person_detail_full = AsyncMock(return_value=profile)
        login = await self.v11.get_login_info({})
        assert login["extra"]["uid"] == profile.uid
        await self.v11.get_stranger_info({"user_id": login["user_id"]})
        self.bot.person.get_person_detail_full.assert_awaited_once_with(self.bot.config.person_uid)
        old = self.v11.ids.create_id(make_user_source(self.bot.config.person_uid))
        me = await self.v11.get_stranger_info({"user_id": old.number})
        assert me["user_id"] == login["user_id"]
        peer = self.v11.ids.create_id("peer")
        other = await self.v11.get_stranger_info({"user_id": peer.number})
        assert other["user_id"] == peer.number
        self.bot.person.get_person_detail_full.assert_awaited_with("peer")

    async def test_v11_explicit_self_id_applies_to_all_event_types(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo.from_api({"uid": uid}))
        ids = IdStore(self.root / "events.db")
        message = MessageEvent(
            event_name="message.private", event_type=7, is_private=True,
            message=Message.from_api({
                "person": uid, "channel": "session", "messageId": "m", "target": "peer",
                "text": f"(met){uid}(met)", "mentionList": [{"person": uid}],
            }),
        )
        recall = MessageDeleteEvent(
            event_name="recall.private", event_type=6, channel="session", messageId="m", person=uid,
        )
        friend = FriendRequestEvent(event_name="friend.request", event_type=2, person="peer")
        for account in ("custom", 123):
            expected = ids.create_id(make_self_source(str(account))).number
            echo, notice, request, meta, unknown = [
                await to_v11_event(event, self_id=account, ids=ids, bot=self.bot, store=self.v11.store)
                for event in (message, recall, friend, Event(event_name="other", event_type=99), {})
            ]
            assert {event["self_id"] for event in (echo, notice, request, meta, unknown)} == {expected}
            assert echo["user_id"] == notice["user_id"] == echo["message"][0]["data"]["qq"] == expected
            assert request["user_id"] == ids.create_id(make_user_source("peer")).number
            assert echo["message_id"] == notice["message_id"]
            assert parse_message_source(ids.resolve_id(echo["message_id"]).source)[2] == str(account)

    async def test_v11_event_override_keeps_adapter_login(self) -> None:
        uid = self.bot.config.person_uid
        recall = MessageDeleteEvent(
            event_name="recall", event_type=8, area="a", channel="c", messageId="m", person=uid,
        )
        other = await to_v11_event(
            recall, self_id="other", ids=self.v11.ids, bot=self.bot, store=self.v11.store,
        )
        assert other["self_id"] == other["user_id"] != self.v11.self_id
        assert self.v11.ids.resolve_id(other["self_id"]).source == "self:other"
        assert self.v11.ids.user_id(uid) == self.v11.self_id

    async def test_v11_unknown_sender_is_not_the_login(self) -> None:
        self.bot.person.get_person_info = AsyncMock()
        message = MessageEvent(
            event_name="message", event_type=9, message=Message(area="a", channel="c", messageId="m"),
        )
        recall = MessageDeleteEvent(event_name="recall", event_type=8, area="a", channel="c", messageId="m")
        friend = FriendRequestEvent(event_name="friend.request", event_type=2)
        events = [await self.v11.emit_event(event) for event in (message, recall, friend)]
        assert {event["self_id"] for event in events} == {self.v11.self_id}
        assert {event["user_id"] for event in events} == {0}
        assert events[0]["sender"] == {"user_id": 0, "nickname": ""}
        self.bot.person.get_person_info.assert_not_awaited()

    async def test_v11_non_user_ids_cannot_open_private_sessions(self) -> None:
        self.bot.messages.open_private_session = AsyncMock()
        for source in ("self:other", "group:a:c", "message:a:c::m"):
            number = self.v11.ids.create_id(source).number
            with self.assertRaises(ValueError):
                await self.v11.send_private_msg({"user_id": number, "message": "test"})
        self.bot.messages.open_private_session.assert_not_awaited()

    async def test_v11_default_account_matches_private_send_and_recall(self) -> None:
        uid = self.bot.config.person_uid
        adapter = OneBotV11Adapter(self.bot, "", db_path=self.root / "login.db")
        assert adapter.self_oopz_id == uid
        assert adapter.ids.resolve_id(adapter.self_id).source == make_self_source(uid)
        self.bot.messages._request_data = AsyncMock(side_effect=[{"sessionId": "s"}, {"messageId": "m"}])
        sent = await adapter.send_private_msg({"user_id": adapter.ids.user_id("peer"), "message": "test"})
        notice = await adapter.emit_event(MessageDeleteEvent(
            event_name="recall.private", event_type=6, channel="s", messageId="m", person=uid,
        ))
        assert notice["self_id"] == notice["user_id"] == adapter.self_id
        assert notice["message_id"] == sent["message_id"]
        assert notice["extra"]["oopz_target_id"] == "peer"

    async def test_v11_private_event_without_author_keeps_recipient(self) -> None:
        self.bot.messages._request_data = AsyncMock(side_effect=[{"sessionId": "s"}, {"messageId": "m"}])
        sent = await self.v11.send_private_msg({"user_id": self.v11.ids.user_id("peer"), "message": "test"})
        edit = MessageEvent(
            event_name="message.private.edit", event_type=56, is_private=True,
            message=Message(channel="s", messageId="m", text="edit"),
        )
        recall = MessageDeleteEvent(event_name="recall.private", event_type=6, channel="s", messageId="m")
        for event in (edit, recall):
            payload = await self.v11.emit_event(event)
            assert payload["user_id"] == 0
            assert payload["message_id"] == sent["message_id"]
            assert payload["extra"]["oopz_target_id"] == "peer"

    async def test_v11_query_keeps_group_and_login_id_after_self_echo(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo.from_api({"uid": uid, "name": "bot"}))
        self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        sent = await self.v11.send_msg({
            "group_id": 1, "area": "a", "channel_id": "c", "message": "test",
        })
        before = await self.v11.get_msg(sent)
        echo = await self.v11.emit_event(MessageEvent(
            event_name="message", event_type=9, message=Message.from_api({
                "person": uid, "messageId": "m", "area": "a", "channel": "c",
                "text": f"(met){uid}(met)", "mentionList": [{"person": uid}],
            }),
        ))
        after = await self.v11.get_msg(sent)
        notice = await self.v11.emit_event(MessageDeleteEvent(
            event_name="recall", event_type=8, area="a", channel="c", messageId="m", person=uid,
        ))
        assert before["group_id"] == after["group_id"] == echo["group_id"] == notice["group_id"]
        assert before["sender"]["user_id"] == after["sender"]["user_id"] == self.v11.self_id
        assert echo["user_id"] == notice["user_id"] == echo["message"][0]["data"]["qq"] == self.v11.self_id

    async def test_send_response_keeps_earlier_channel_echo(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid=uid, name="bot"))
        group = self.v11.ids.create_id(make_group_source(area="a", channel="c")).number
        for adapter in (self.v11, self.v12):
            with self.subTest(protocol=adapter.protocol):
                frame = {"event": 9, "body": {"data": {
                    "messageId": "m", "area": "a", "channel": "c", "person": uid, "text": "test",
                }}}
                echo = await adapter.emit_event(self.bot.parser.parse(frame))
                self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
                if adapter is self.v11:
                    sent = await adapter.send_group_msg({"group_id": group, "message": "test"})
                    stored = await adapter.get_msg(sent)
                    assert stored["sender"] == echo["sender"]
                    assert stored["message"] == echo["message"]
                else:
                    sent = await adapter.send_message({
                        "detail_type": "channel", "guild_id": "a", "channel_id": "c", "message": "test",
                    })
                assert echo["message_id"] == sent["message_id"]
                record = adapter.store.get(str(sent["message_id"]))
                assert record.user_id == uid
                assert record.raw == (echo if adapter is self.v11 else frame)

    async def test_private_response_supplies_missing_recipient_after_echo(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid=uid, name="bot"))
        frame = {"event": 7, "body": {"data": {
            "messageId": "m", "channel": "s", "person": uid, "text": "test",
        }}}
        for adapter in (self.v11, self.v12):
            with self.subTest(protocol=adapter.protocol):
                echo = await adapter.emit_event(self.bot.parser.parse(frame))
                self.bot.messages._request_data = AsyncMock(side_effect=[{"sessionId": "s"}, {"messageId": "m"}])
                if adapter is self.v11:
                    sent = await adapter.send_private_msg({"user_id": adapter.ids.user_id("peer"), "message": "test"})
                else:
                    sent = await adapter.send_message({"detail_type": "private", "user_id": "peer", "message": "test"})
                assert echo["message_id"] == sent["message_id"]
                record = adapter.store.get(str(sent["message_id"]))
                assert record.target == "peer"
                assert record.raw == (echo if adapter is self.v11 else frame)

    async def test_private_recall_never_uses_author_as_missing_recipient(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid=uid))
        event = MessageEvent(
            event_name="message.private", event_type=7, is_private=True,
            message=Message(channel="s", messageId="m", person=uid, text="test"),
        )
        for adapter, recipient in ((self.v11, self.v11.ids.user_id("peer")), (self.v12, "peer")):
            with self.subTest(protocol=adapter.protocol):
                request = self.bot.messages._request_data = AsyncMock(return_value={"status": True})
                echo = await adapter.emit_event(event)
                params = {"message_id": echo["message_id"]}
                result = await adapter.call_action("delete_msg", params)
                assert result["status"] == "failed"
                request.assert_not_awaited()
                result = await adapter.call_action("delete_msg", {**params, "user_id": recipient})
                assert result["status"] == "ok"
                assert request.await_args.kwargs["body"]["target"] == "peer"

    async def test_v11_cleanup_preserves_recall_destination(self) -> None:
        adapter = OneBotV11Adapter(self.bot, "music:prod", db_path=self.root / "recall.db")
        self.bot.messages._request_data = AsyncMock(side_effect=[
            {"sessionId": "session"}, {"messageId": "m"}, {"messageId": "g"},
        ])
        user = adapter.ids.user_id("peer")
        private = await adapter.send_private_msg({"user_id": user, "message": "hi"})
        group = await adapter.send_group_msg({"group_id": 1, "area": "a", "channel_id": "c", "message": "hi"})
        assert await adapter.cleanup_message_mapping({"older_than_seconds": 0}) == {"deleted": 2}

        request = self.bot.messages._request_data = AsyncMock(return_value={"status": True})
        context = {"oopz_area_id": "a", "oopz_channel_id": "other"}
        await adapter.delete_msg({**private, **context, "user_id": user})
        body = request.await_args.kwargs["body"]
        assert request.await_args.args[1].endswith("/recallIm")
        assert (body["channel"], body["target"], body["messageId"]) == ("session", "peer", "m")
        await adapter.delete_msg({**private, "target": "123456"})
        assert request.await_args.kwargs["body"]["target"] == "123456"
        await adapter.delete_msg({**group, **context})
        body = request.await_args.kwargs["body"]
        assert (body["area"], body["channel"], body["messageId"]) == ("a", "c", "g")
        await adapter.delete_msg({"message_id": 123, **context})
        body = request.await_args.kwargs["body"]
        assert (body["area"], body["channel"], body["messageId"]) == ("a", "other", "123")

    async def test_v11_wrong_group_source_does_not_use_explicit_channel(self) -> None:
        self.bot.messages.send_message = AsyncMock()
        for number in (self.v11.ids.user_id("peer"), self.v11.self_id):
            response = await self.v11.call_action("send_group_msg", {
                "group_id": number, "area": "a", "channel_id": "c", "message": "test",
            })
            assert response["retcode"] == 1400
        self.bot.messages.send_message.assert_not_awaited()

    async def test_invalid_locations_never_open_sessions_or_recall_messages(self) -> None:
        request = self.bot.messages._request_data = AsyncMock()
        for action, params in (
            ("send_group_msg", {"group_id": 1, "area": ["a"], "channel_id": "c", "message": "hi"}),
            ("delete_msg", {"message_id": 1, "area": ["a"], "channel_id": "c", "target": "user"}),
        ):
            assert (await self.v11.call_action(action, params))["retcode"] == 1400
        for action, params in (
            ("send_message", {"detail_type": "private", "user_id": ["user"], "message": "hi"}),
            ("delete_message", {"message_id": "1", "guild_id": "a", "channel_id": {"id": "c"}}),
        ):
            assert (await self.v12.call_action(action, params))["retcode"] == 10003
        request.assert_not_awaited()

    async def test_invalid_action_and_segment_do_not_send(self) -> None:
        self.bot.messages._request_data = AsyncMock()
        for kind in (None, False, [], ""):
            result = await self.v11.call_action("send_msg", {
                "message_type": kind, "user_id": self.v11.ids.user_id("peer"), "message": "hi",
            })
            assert result["retcode"] == 1400
        for adapter, action, params, code, segment_code in (
            (self.v11, "send_private_msg", {"user_id": self.v11.ids.user_id("peer")}, 1400, 1400),
            (self.v12, "send_message", {"detail_type": "private", "user_id": "peer"}, 10001, 10006),
        ):
            response = await adapter.call_action_payload({"action": "get_status", "params": [], "echo": "bad"})
            assert response["retcode"] == code and response["echo"] == "bad"
            for segment in (
                None, {}, {"type": "text", "data": []}, {"type": "text", "data": {}},
                {"type": "at", "data": {}}, {"type": "image", "data": {}},
                {"type": "image", "data": {"file": ["a", "b"], "url": "https://example.test/image"}},
                {"type": "image", "data": {"file": [], "file_id": [], "url": "https://example.test/image"}},
                {"type": "image", "data": {"file": "/im/a.png", "url": False}},
                {"type": "image", "data": {"file": "/im/a.gif", "display_name": 123}},
                {"type": "image", "data": {"file": "/im/a.gif", "display_name": False}},
                {"type": "image", "data": {"url": "https://example.test/image", "width": "bad"}},
            ):
                response = await adapter.call_action(action, {**params, "message": [segment]})
                assert response["retcode"] == segment_code
            for empty in (123, "", [], [{"type": "text", "data": {"text": ""}}]):
                response = await adapter.call_action(action, {**params, "message": empty})
                assert response["retcode"] == (1400 if adapter is self.v11 else 10003)
        self.bot.messages._request_data.assert_not_awaited()

    async def test_bad_image_metadata_cannot_replace_a_cached_image(self) -> None:
        key, url = "/im/cover.png", "https://example.test/cover.png"
        cached = await self.bot.media.prepare_image(Image(file_key=key, url=url, width=32, height=16))
        request = self.bot.messages._request_data = AsyncMock()
        for adapter, action, params, field, code in (
            (self.v11, "send_group_msg", {"group_id": 1, "area": "a", "channel_id": "c"}, "file", 1400),
            (self.v12, "send_message", {"detail_type": "channel", "guild_id": "a", "channel_id": "c"}, "file_id", 10006),
        ):
            for name, value in (
                ("width", 1.75), ("height", True), ("file_size", -1), ("animated", "bogus"),
                ("url", "relative.png"), ("preview_file_key", ["bad"]), ("hash", {"bad": 1}),
                ("url", "https://example.test:bad/a.png"), ("url", "https://example.test:99999/a.png"),
            ):
                segment = {"type": "image", "data": {field: key, name: value}}
                response = await adapter.call_action(action, {**params, "message": [segment]})
                assert response["retcode"] == code, (name, response)
            assert await self.bot.media.prepare_image(Image(file_key=key)) == cached
        request.assert_not_awaited()

    def test_v11_cq_image_metadata_uses_integer_and_boolean_values(self) -> None:
        image, = from_v11_message("[CQ:image,file=/im/a.gif,width=32,height=16,file_size=123,animated=true]")
        assert (image.width, image.height, image.file_size, image.animated) == (32, 16, 123, True)

    async def test_invalid_images_fail_before_upload_or_send(self) -> None:
        media = self.bot.media
        media._request_data = AsyncMock()
        self.bot.messages._request_data = AsyncMock()
        png = BytesIO()
        PillowImage.new("RGB", (64, 64)).save(png, format="PNG")
        buf = BytesIO()
        PillowImage.new("RGB", (8, 8), "red").save(
            buf, format="GIF", save_all=True, duration=100,
            append_images=[PillowImage.new("RGB", (8, 8), "blue")],
        )
        gif = buf.getvalue()
        second = gif.rindex(b"\x21\xf9\x04")
        # 分别截断第二帧的控制扩展和图像描述符。
        samples = (b"not an image", b"P6", png.getvalue()[:24], gif[:second + 1], gif[:gif.index(b",", second) + 2])

        async def check_codes(payload):
            data = base64.b64encode(payload).decode()
            result = await self.v12.call_action("upload_file", {"type": "data", "name": "image.png", "data": data})
            assert result["retcode"] == 10003
            for adapter, action, params, field, code in (
                (self.v11, "send_group_msg", {"group_id": 1, "area": "a", "channel_id": "c"}, "file", 1400),
                (self.v12, "send_message", {"detail_type": "channel", "guild_id": "a", "channel_id": "c"}, "file_id", 10006),
            ):
                result = await adapter.call_action(action, {
                    **params, "message": [{"type": "image", "data": {field: "base64://" + data}}],
                })
                assert result["retcode"] == code

        for payload in samples:
            await check_codes(payload)
        with patch.object(PillowImage, "MAX_IMAGE_PIXELS", 16):
            await check_codes(gif)
        media._request_data.assert_not_awaited()
        self.bot.messages._request_data.assert_not_awaited()

    async def test_v12_rejects_reference_without_content_and_invalid_ids(self) -> None:
        self.bot.messages._request_data = AsyncMock()
        params = {"detail_type": "private", "user_id": "peer"}
        text = {"type": "text", "data": {"text": "hi"}}
        for message, code in (
            ([{"type": "reply", "data": {"message_id": "original"}}], 10003),
            ([{"type": "reply", "data": {"message_id": "original"}}] * 2 + [text], 10006),
            ([{"type": "reply", "data": {"message_id": {"id": "m"}}}, text], 10006),
            ([{"type": "mention", "data": {"user_id": ["peer"]}}, text], 10006),
        ):
            result = await self.v12.call_action("send_message", {**params, "message": message})
            assert result["retcode"] == code
        self.bot.messages._request_data.assert_not_awaited()

    async def test_cleanup_age_keeps_default_and_honors_zero(self) -> None:
        for adapter in (self.v11, self.v12):
            for age in (0, "0"):
                # 消息时间来自网关，可能晚于本地系统时间。
                with patch("oopz_sdk.adapters.onebot.v12.types.time.time", return_value=2000):
                    key = "123" if adapter is self.v11 else "oopz:local"
                    adapter.store.save(MessageRecord(key, "m", "private", created_at=2001))
                    assert await adapter.cleanup_message_mapping({}) == {"deleted": 0}
                    assert await adapter.cleanup_message_mapping({"older_than_seconds": age}) == {"deleted": 1}

    def test_standalone_message_store_accepts_caller_ids(self) -> None:
        store = MessageStore(self.root / "messages.db")
        store.save(MessageRecord("local", "m", "private", channel="s", user_id="peer"))
        assert store.get("local").oopz_message_id == "m"
        assert store.get_author("m", "private", "", "s") == "peer"
        assert store.cleanup(0) == 1
        assert store.get("local") is None

    def test_v11_ignores_custom_ids_starting_with_digits(self) -> None:
        v11 = self.v11.store
        store = MessageStore(v11.db_path)
        store.save(MessageRecord("123:local", "custom", "private", channel="s", user_id="other", created_at=1))
        assert v11.get("123:local") is None
        assert v11.get_author("custom", "private", "", "s") == ""
        for age in (60, 0):
            v11.save(MessageRecord("123", "m", "private", channel="s", user_id="peer", created_at=1))
            assert v11.get("123").user_id == v11.get_author("m", "private", "", "s") == "peer"
            assert v11.cleanup(age) == 1
            assert store.get("123") is None
            assert store.get("123:local").user_id == "other"

    def test_wrong_protocol_cannot_overwrite_existing_message(self) -> None:
        db = self.root / "shared.db"
        v11, v12 = MessageStore(db, version=11), MessageStore(db, version=12)
        for owner, other, key in ((v11, v12, "123"), (v12, v11, "oopz:abc")):
            owner.save(MessageRecord(key, "original", "private"))
            with self.assertRaises(ValueError):
                other.save(MessageRecord(key, "wrong", "private"))
            assert owner.get(key).oopz_message_id == "original"
            assert other.get(key) is None

    async def test_shared_database_keeps_each_protocol_messages_separate(self) -> None:
        db = self.root / "shared.db"
        v11 = OneBotV11Adapter(self.bot, "me", db_path=db)
        v12 = OneBotV12Adapter(self.bot, "me", db_path=db)
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer"))
        event = MessageEvent(event_name="message", event_type=9, message=Message(
            area="a", channel="c", message_id="m", sender_id="peer", text="ping", timestamp="1",
        ))
        for cleanup, other, age in ((v11, v12, 0), (v12, v11, 60)):
            first = await cleanup.emit_event(event)
            second = await other.emit_event(event)
            assert cleanup.store.get(str(second["message_id"])) is None
            assert await cleanup.cleanup_message_mapping({"older_than_seconds": age}) == {"deleted": 1}
            assert cleanup.store.get(str(first["message_id"])) is None
            assert other.store.get(str(second["message_id"])).oopz_message_id == "m"

        await v11.emit_event(MessageEvent(
            event_name="message.private", event_type=7, is_private=True,
            message=Message(channel="s", message_id="dm", sender_id="peer", text="hi"),
        ))
        assert v11.store.get_author("dm", "private", "", "s") == "peer"
        assert v12.store.get_author("dm", "private", "", "s") == ""

    async def test_v11_missing_nickname_preserves_event_but_auth_failure_propagates(self) -> None:
        self.bot.add_adapter(self.v11)
        self.bot.add_adapter(self.v12)
        self.bot.person.get_person_info = AsyncMock(side_effect=[
            OopzApiError("person detail not found"), OopzAuthError("login expired"),
        ])
        received = AsyncMock()
        self.bot.on_message(received)
        frame = json.dumps({"event": 9, "body": {"data": {
            "person": "peer", "area": "a", "channel": "c", "messageId": "m", "text": "test",
        }}})
        await self.bot._handle_ws_message(frame)
        assert (await self.v11.get_latest_events({}))[-1]["sender"]["nickname"] == ""
        assert (await self.v12.get_latest_events({}))[-1]["original_message_id"] == "m"
        received.assert_awaited_once()
        with self.assertRaises(OopzAuthError):
            await self.bot._handle_ws_message(frame)

    async def test_invalid_group_management_arguments_do_not_modify_the_area(self) -> None:
        adapter = OneBotV11Adapter(
            self.bot, "me", db_path=self.root / "actions.db", enable_set_group_kick_as_area_kick=True,
        )
        group = adapter.ids.create_id(make_group_source(area="a", channel="c")).number
        user = adapter.ids.user_id("peer")
        self.bot.channels.update_channel = AsyncMock()
        self.bot.areas.edit_area_name = AsyncMock()
        self.bot.moderation.remove_from_area = AsyncMock()
        self.bot.moderation.block_user_in_area = AsyncMock()
        for name in (None, ["room"], False):
            result = await adapter.call_action("set_group_name", {"group_id": group, "group_name": name})
            assert result["retcode"] == 1400
        assert await adapter.set_group_name({"group_id": group, "group_name": ""}) == {}
        for name in (123, "  "):
            guild = await self.v12.call_action("set_guild_name", {"guild_id": "a", "guild_name": name})
            channel = await self.v12.call_action("set_channel_name", {
                "guild_id": "a", "channel_id": "c", "channel_name": name,
            })
            assert guild["retcode"] == channel["retcode"] == 10003
        result = await adapter.call_action("set_group_kick", {
            "group_id": group, "user_id": user, "reject_add_request": "invalid",
        })
        assert result["retcode"] == 1400
        self.bot.channels.update_channel.assert_not_awaited()
        self.bot.areas.edit_area_name.assert_not_awaited()
        self.bot.moderation.remove_from_area.assert_not_awaited()
        self.bot.moderation.block_user_in_area.assert_not_awaited()

    async def test_management_actions_report_oopz_failures(self) -> None:
        v11 = OneBotV11Adapter(
            self.bot, "me", db_path=self.root / "actions.db", enable_area_scoped_group_ban=True,
            enable_set_group_kick_as_area_kick=True, enable_set_group_leave_as_area_leave=True,
        )
        group = v11.ids.createId(make_group_source(area="a", channel="c")).number
        user = v11.ids.user_id("peer")
        denied = OperationResult.from_api({"status": False, "message": "denied"})
        self.bot.person.set_user_remark_name = AsyncMock()
        friend = {"flag": "oopz_friend_request:1:peer", "approve": True, "remark": "friend"}
        for adapter, action, params, service, method in (
            (v11, "set_group_ban", {"group_id": group, "user_id": user, "duration": 60},
             self.bot.moderation, "mute_user"),
            (v11, "set_group_kick", {"group_id": group, "user_id": user}, self.bot.moderation, "remove_from_area"),
            (v11, "set_group_leave", {"group_id": group}, self.bot.areas, "leave_area"),
            (v11, "set_group_name", {"group_id": group, "group_name": "name"}, self.bot.channels, "update_channel"),
            (v11, "set_friend_add_request", friend, self.bot.person, "post_friendship_response"),
            (self.v12, "set_guild_name", {"guild_id": "a", "guild_name": "name"}, self.bot.areas, "edit_area_name"),
            (self.v12, "set_channel_name", {"guild_id": "a", "channel_id": "c", "channel_name": "name"},
             self.bot.channels, "update_channel"),
        ):
            with self.subTest(action=action), patch.object(service, method, return_value=denied):
                response = await adapter.call_action(action, params, echo="test")
                assert response["status"] == "failed" and response["retcode"] != 0
                assert response["message"] == "denied" and response["echo"] == "test"
        self.bot.person.set_user_remark_name.assert_not_awaited()
        self.bot.person.post_friendship_response = AsyncMock(return_value=OperationResult(ok=True))
        self.bot.person.set_user_remark_name.return_value = denied
        assert (await v11.call_action("set_friend_add_request", friend))["status"] == "failed"
        self.bot.person.set_user_remark_name.assert_awaited_once_with("peer", "friend")

    async def test_channel_info_preserves_guild_and_reports_query_failure(self) -> None:
        params = {"guild_id": "a", "channel_id": "c"}
        self.bot.channels._request_data = AsyncMock(return_value={"channel": "c", "name": "test"})
        info = await self.v12.get_channel_info(params)
        assert info["extra"]["guild_id"] == "a"
        self.bot.areas._request_data = AsyncMock(return_value=[{"channels": [{"id": "c", "name": "test"}]}])
        channel, = await self.v12.get_channel_list({"guild_id": "a"})
        assert channel["guild_id"] == "a"

        group_id = self.v11.ids.create_id(make_group_source(area="a", channel="c")).number
        self.bot.channels._request_data.side_effect = OopzApiError("denied")
        response = await self.v11.call_action("get_group_info", {"group_id": group_id})
        assert response["status"] == "failed" and response["message"] == "denied"

    async def test_v12_guild_list_contains_only_areas(self) -> None:
        self.bot.person._request_data = AsyncMock(return_value=[
            {"id": "room", "itemType": "TALKROOM"},
            {"id": "a", "name": "域", "code": "1", "avatar": "pic", "owner": "u", "itemType": "AREA", "areaLevel": 2},
        ])
        self.assertEqual(await self.v12.get_guild_list({}), [{
            "guild_id": "a", "guild_name": "域",
            "extra": {"code": "1", "avatar": "pic", "level": 2, "owner": "u"},
        }])

    async def test_v11_member_and_friend_queries_use_login_id(self) -> None:
        uid = self.bot.config.person_uid
        adapter = self.v11
        ids, login = adapter.ids, adapter.self_id
        group_id = ids.create_id(make_group_source(area="a", channel="c")).number
        self.bot.areas.get_all_area_members = AsyncMock(return_value=[SimpleNamespace(uid=uid, role=7)])
        self.bot.areas.get_area_info = AsyncMock(return_value=SimpleNamespace(
            role_list=[SimpleNamespace(role_id=7, name="域主")],
        ))
        self.bot.areas.get_user_area_nicknames = AsyncMock(return_value={uid: "card"})
        self.bot.areas.get_area_user_detail = AsyncMock(return_value=SimpleNamespace(
            roles=[SimpleNamespace(role_id=7)], disable_text_to="1234000",
        ))
        self.bot.person.get_person_infos_batch = AsyncMock(return_value=[UserInfo(uid=uid, name="bot", memberLevel=3)])
        self.bot.person.get_friendship = AsyncMock(return_value=[
            SimpleNamespace(uid=uid, name="bot"), SimpleNamespace(uid="peer", name="other"),
        ])
        self.bot.person.get_self_detail = AsyncMock(return_value=Profile(name="bot"))
        detail = await adapter.get_group_member_info({"group_id": group_id, "user_id": login})
        member, = await adapter.get_group_member_list({"group_id": group_id})
        me, peer = await adapter.get_friend_list()
        assert (await adapter.get_login_info())["user_id"] == login == ids.user_id(uid)
        assert member["user_id"] == me["user_id"] == login
        assert peer["user_id"] == ids.create_id(make_user_source("peer")).number
        assert member["role"] == "owner" and member["card"] == "card"
        assert member["extra"]["member_level"] == 3
        assert detail == {**member, "shut_up_timestamp": 1234}

    async def test_v12_empty_voice_room_skips_user_queries(self) -> None:
        self.bot.channels.get_voice_channel_members = AsyncMock(return_value=SimpleNamespace(
            channel_members={"empty": []},
        ))
        self.bot.areas.get_user_area_nicknames = AsyncMock()
        for channel in ("empty", "text"):
            assert await self.v12.get_channel_member_list({"guild_id": "a", "channel_id": channel}) == []
        self.bot.areas.get_user_area_nicknames.assert_not_awaited()

    async def test_v12_custom_self_id_uses_oopz_uid_for_remarks(self) -> None:
        person = self.bot.person
        person._request_data = AsyncMock(return_value={
            "userRemarkNames": [{"uid": "peer", "remarkName": "friend"}],
        })
        person.get_friendship = AsyncMock(return_value=[
            SimpleNamespace(uid="peer", name="name"), SimpleNamespace(uid=self.bot.config.person_uid, name="bot"),
        ])
        person.get_person_detail_full = AsyncMock(return_value=Profile(name="name"))
        friend, me = await self.v12.get_friend_list({})
        user = await self.v12.get_user_info({"user_id": "peer"})
        assert friend["user_id"] == user["user_id"] == "peer"
        assert me["user_id"] == self.v12.self_id
        assert friend["user_remark"] == user["user_remark"] == "friend"
        for call in person._request_data.await_args_list:
            assert call.kwargs["params"] == {"uid": self.bot.config.person_uid}

    async def test_v12_self_mention_and_lookup_use_the_same_account(self) -> None:
        uid = self.bot.config.person_uid
        adapter = self.v12
        event = await adapter.emit_event(MessageEvent(event_name="message", event_type=9, message=Message(
            area="a", channel="c", sender_id="peer", message_id="m",
            text=f"(met){uid}(met) ping (met)other(met)",
            mention_list=[{"person": uid}, {"person": "other"}],
        )))
        me = event["self"]["user_id"]
        assert event["message"][0]["data"]["user_id"] == me == "me"
        assert event["message"][-1]["data"]["user_id"] == "other"
        assert event["user_id"] == "peer"
        req = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "reply"})
        await adapter.send_message({
            "detail_type": "channel", "guild_id": "a", "channel_id": "c", "message": event["message"],
        })
        sent = req.await_args.kwargs["body"]["message"]
        assert [item["person"] for item in sent["mentionList"]] == [uid, "other"]
        assert f"(met){uid}(met)" in sent["text"]
        self.bot.person.get_person_detail_full = AsyncMock(return_value=Profile(uid=uid, name="bot"))
        self.bot.person.get_person_remark_name = AsyncMock(return_value=SimpleNamespace(user_remark_names=[]))
        result = await adapter.get_user_info({"user_id": me})
        assert result["user_id"] == me
        self.bot.person.get_person_detail_full.assert_awaited_once_with(uid=uid)
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid=uid))
        self.bot.areas.get_user_area_nicknames = AsyncMock(return_value={uid: "bot"})
        member = await adapter.get_channel_member_info({"guild_id": "a", "channel_id": "c", "user_id": me})
        assert (member["user_id"], member["user_displayname"]) == (me, "bot")
        self.bot.person.get_person_info.assert_awaited_once_with(uid)

    async def test_v12_default_account_uses_person_uid(self) -> None:
        uid = self.bot.config.person_uid
        adapter = OneBotV12Adapter(self.bot, "", db_path=self.root / "login.db")
        self.bot.person.get_self_detail = AsyncMock(return_value=Profile(uid=uid, name="bot"))
        login = await adapter.get_self_info({})
        status = await adapter.get_status({})
        event = await adapter.emit_event(Event(event_name="other", event_type=99))
        assert login["user_id"] == status["bots"][0]["self"]["user_id"] == event["self"]["user_id"] == uid
        assert self.v12.self_info["user_id"] == "me"

    async def test_status_tracks_connection_and_version(self) -> None:
        ready = AsyncMock()
        self.bot.on_ready(ready)
        self.bot.ws.transport = SimpleNamespace(closed=False)
        assert not (await self.v11.get_status({}))["online"]
        frame = json.dumps({"event": 1, "body": "{}"})
        await self.bot._handle_ws_message(frame)
        await self.bot._handle_ws_message(frame)
        ready.assert_awaited_once()
        assert (await self.v11.get_status({})) == {"online": True, "good": True}
        assert (await self.v12.get_status({}))["bots"][0]["online"]
        self.bot.ws.transport.closed = True
        assert not (await self.v11.get_status({}))["good"]
        await self.bot._handle_close(CloseInfo(reconnecting=True))
        self.bot.ws.transport.closed = False
        assert not (await self.v12.get_status({}))["good"]
        await self.bot._handle_ws_message(frame)
        assert ready.await_count == 2
        assert (await self.v11.get_version_info({}))["app_version"] == __version__
        assert (await self.v12.get_version({}))["version"] == __version__

    async def test_unsubscribing_before_shutdown_releases_both_listeners(self) -> None:
        for server in (OneBotV11Server(self.v11), OneBotV12Server(self.v12)):
            server.config.port = 0
            await server.start()
            self.addAsyncCleanup(server.stop)
            session, runner = server._session, server.runner
            port = runner.addresses[0][1]
            server.adapter.remove_event_sink(server.broadcast_event)
            await server.stop()
            assert session.closed and not runner.addresses
            server.config.port = port
            await server.start()
            assert server.runner.addresses[0][1] == port
            await server.stop()

    async def test_event_subscription_and_latest_limit(self) -> None:
        for adapter, code in ((self.v11, 1400), (self.v12, 10003)):
            events = []
            adapter.add_event_sink(events.append)
            adapter.add_event_sink(events.append)
            event = Event(event_name="channel.update", event_type=12)
            first = await adapter.emit_event(event)
            adapter.remove_event_sink(events.append)
            second = await adapter.emit_event(event)
            assert events == [first]
            assert await adapter.get_latest_events({}) == [first, second]
            assert await adapter.get_latest_events({"limit": 0}) == [first, second]
            assert await adapter.get_latest_events({"limit": "1"}) == [second]
            for limit in (1.5, -1, "-1"):
                result = await adapter.call_action("get_latest_events", {"limit": limit})
                assert result["retcode"] == code

    async def test_event_sink_auth_error_stops_bot_before_message_callback(self) -> None:
        for adapter_type in (OneBotV11Adapter, OneBotV12Adapter):
            bot = OopzBot(replace(self.bot.config))
            bot.config.warmup_self_identity = False
            adapter = bot.add_adapter(adapter_type(bot, "me", db_path=self.root / "sinks.db"))
            bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer"))
            bot.ws.transport = AsyncMock(closed=False)
            bot.ws.transport.recv.side_effect = [json.dumps({"event": 9, "body": {"data": {
                "area": "a", "channel": "c", "messageId": "m", "person": "peer", "text": "ping",
            }}})]
            error = OopzAuthError("login expired", status_code=401)
            errors = []
            bot.on_error(lambda ctx, exc: errors.append(exc))
            received = AsyncMock()
            bot.on_message(received)

            async def sink(event):
                if "message_id" in event:
                    raise error

            adapter.add_event_sink(sink)
            with self.assertRaises(OopzAuthError) as raised:
                await asyncio.wait_for(bot.run(), 2)
            assert raised.exception is error
            assert errors == [error]
            received.assert_not_awaited()
            bot.ws.transport.recv.assert_awaited_once()

    async def test_v12_websocket_registers_without_business_events(self) -> None:
        server = OneBotV12Server(self.v12)
        server.config.port = 0
        self.bot.ws.transport = SimpleNamespace(closed=False)
        frame = json.dumps({"event": 1, "body": "{}"})
        get_version = self.v12.get_version

        async def version(params):
            await self.v12._send_status_update(None)
            return await get_version(params)

        self.v12.get_version = version
        await server.start()
        try:
            port = server.runner.addresses[0][1]
            async with ClientSession() as client:
                async with client.ws_connect(f"http://127.0.0.1:{port}/onebot/v12") as ws:
                    connect = await ws.receive_json(timeout=2)
                    assert connect["detail_type"] == "connect"
                    assert connect["version"] == await get_version({})
                    await self.bot._handle_ws_message(frame)
                    await self.bot._handle_close(CloseInfo(reconnecting=True))
                    await self.bot._handle_ws_message(frame)
                    for online in (False, True, False, True):
                        event = await ws.receive_json(timeout=2)
                        assert event["detail_type"] == "status_update"
                        assert event["status"]["bots"] == [{"self": self.v12.self_info, "online": online}]
        finally:
            await server.stop()

    async def test_stop_during_initial_events_closes_forward_websocket(self) -> None:
        send_str = web.WebSocketResponse.send_str
        for server, path, last in (
            (OneBotV11Server(self.v11), "/", "connect"),
            (OneBotV12Server(self.v12), "/onebot/v12", "status_update"),
        ):
            with self.subTest(path=path):
                shutdown = asyncio.Event()

                async def on_shutdown(app, gate=shutdown):
                    gate.set()

                async def send_initial(ws, data, *args, gate=shutdown, expected=last, **kwargs):
                    await send_str(ws, data, *args, **kwargs)
                    event = json.loads(data)
                    if event.get("detail_type", event.get("sub_type")) == expected:
                        # 客户端已收到初始事件，服务端尚未登记连接。
                        await gate.wait()

                server.app.on_shutdown.append(on_shutdown)
                server.config.port = 0
                await server.start()
                self.addAsyncCleanup(server.stop)
                port = server.runner.addresses[0][1]
                with patch.object(web.WebSocketResponse, "send_str", send_initial):
                    async with ClientSession() as client:
                        async with client.ws_connect(f"http://127.0.0.1:{port}{path}") as ws:
                            await ws.receive_json(timeout=2)
                            if last == "status_update":
                                await ws.receive_json(timeout=2)
                            _, close = await asyncio.wait_for(asyncio.gather(server.stop(), ws.receive()), 2)
                            assert close.type == WSMsgType.CLOSE
                            assert not server._ws_clients

    async def test_http_and_ws_request_error_codes(self) -> None:
        async with ClientSession() as client:
            for server, path, code in (
                (OneBotV11Server(self.v11), "/", 1400), (OneBotV12Server(self.v12), "/onebot/v12", 10001),
            ):
                server.config.port = 0
                server.config.send_connect_event = False
                server.config.access_token = "test"
                await server.start()
                self.addAsyncCleanup(server.stop)
                url = f"http://127.0.0.1:{server.runner.addresses[0][1]}{path}"
                async with client.get(url.rstrip("/") + "/get_status") as response:
                    assert response.status == 401
                headers = {"Authorization": "Bearer test"}
                if code == 10001:
                    async with client.post(url, json=[], headers=headers) as response:
                        assert response.status == 200 and (await response.json())["retcode"] == code
                async with client.ws_connect(url, headers=headers) as ws:
                    for raw in (b"\xff", b"{bad", b"[]", b"{}"):
                        await ws.send_bytes(raw)
                        assert (await ws.receive_json(timeout=2))["retcode"] == code
                    await ws.send_json({"action": "get_status", "params": {}, "echo": 0})
                    assert (await ws.receive_json(timeout=2))["echo"] == 0

    async def test_v12_config_and_http_get(self) -> None:
        config = OneBotV12Config(enabled=True, port=0, db_path=str(self.root / "http.db"))
        bot = OopzBot(replace(self.bot.config, onebot_v12=config))
        adapter, = bot.adapters
        server, = bot._adapter_servers
        await server.start()
        self.addAsyncCleanup(server.stop)
        base = f"http://127.0.0.1:{server.runner.addresses[0][1]}/onebot/v12"
        await adapter._send_status_update(None)
        await adapter._send_status_update(None)
        async with ClientSession(raise_for_status=True) as client:
            async with client.get(f"{base}/status") as response:
                assert (await response.json())["data"] == await adapter.get_status({})
            async with client.get(f"{base}/get_latest_events?limit=1") as response:
                assert len((await response.json())["data"]) == 1

    async def test_v11_channel_recall_distinguishes_author_from_unknown_operator(self) -> None:
        notice = await self.v11.emit_event(MessageDeleteEvent(
            event_name="recall", event_type=8, area="a", channel="c", messageId="m", person="author",
        ))
        assert notice["notice_type"] == "group_recall"
        assert self.v11._resolve_user_id(notice["user_id"]) == "author"
        assert notice["operator_id"] == 0

    async def test_v12_sent_id_matches_own_message_event(self) -> None:
        self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m", "timestamp": "1"})
        sent = await self.v12.send_message({
            "detail_type": "channel", "guild_id": "a", "channel_id": "c", "message": "test",
        })
        event = await self.v12.emit_event(MessageEvent(
            event_name="message", event_type=9,
            message=Message(area="a", channel="c", person=self.bot.config.person_uid, messageId="m", text="test"),
        ))
        deleted = await self.v12.emit_event(MessageDeleteEvent(
            event_name="recall", event_type=8, area="a", channel="c",
            messageId="m", person=self.bot.config.person_uid,
        ))
        assert deleted["detail_type"] == "channel_message_delete"
        assert event["user_id"] == deleted["user_id"] == self.v12.self_id
        assert deleted["extra"]["oopz_user_id"] == self.bot.config.person_uid
        assert deleted["operator_id"] == ""
        assert deleted["guild_id"] == "a" and deleted["channel_id"] == "c"
        assert event["message_id"] == sent["message_id"] == deleted["message_id"]

    async def test_v12_edit_and_recall_find_author_in_the_same_conversation(self) -> None:
        self.bot.messages._request_data = AsyncMock(side_effect=[{"sessionId": "s"}, {"messageId": "m"}])
        sent = await self.v12.send_message({"detail_type": "private", "user_id": "peer", "message": "test"})
        channel = await self.v12.emit_event(self.bot.parser.parse({
            "event": 9, "body": {"data": {"area": "a", "channel": "c", "person": "other", "messageId": "m"}},
        }))
        edit = await self.v12.emit_event(self.bot.parser.parse({
            "event": 56, "body": {"data": {"channel": "s", "messageId": "m", "text": "edited"}},
        }))
        private_notice = await self.v12.emit_event(self.bot.parser.parse({
            "event": 6, "body": {"channel": "s", "messageId": "m"},
        }))
        channel_notice = await self.v12.emit_event(self.bot.parser.parse({
            "event": 8, "body": {"area": "a", "channel": "c", "messageId": "m"},
        }))
        assert sent["message_id"] == edit["message_id"] == private_notice["message_id"]
        assert private_notice["extra"]["oopz_target_id"] == "peer"
        assert edit["user_id"] == private_notice["user_id"] == self.v12.self_id
        assert private_notice["extra"]["oopz_user_id"] == self.bot.config.person_uid
        assert channel_notice["message_id"] == channel["message_id"]
        assert channel_notice["user_id"] == "other"

    async def test_v11_reply_sends_only_content_and_stays_in_the_conversation(self) -> None:
        group = self.v11.ids.create_id(make_group_source(area="a", channel="c")).number
        peer = self.v11.ids.user_id("peer")
        request = self.bot.messages._request_data = AsyncMock(side_effect=[
            {"messageId": "original"}, {"sessionId": "s"}, {"messageId": "original"},
            {"messageId": "answer"}, {"messageId": "answer"},
        ])
        sent = await self.v11.send_group_msg({"group_id": group, "message": "one"})
        direct = await self.v11.send_private_msg({"user_id": peer, "message": "two"})
        quote = {"type": "reply", "data": {"id": str(sent["message_id"])}}
        text = {"type": "text", "data": {"text": "ok"}}
        await self.v11.send_msg({"group_id": group, "message": [quote, text]})
        body = request.await_args.kwargs["body"]["message"]
        assert (body["text"], body["channel"], body["referenceMessageId"]) == ("ok", "c", "original")
        cq = f"[CQ:reply,id={direct['message_id']}]ok"
        await self.v11.send_msg({"user_id": peer, "message": cq})
        body = request.await_args.kwargs["body"]["message"]
        assert (body["text"], body["channel"], body["target"], body["referenceMessageId"]) == (
            "ok", "s", "peer", "original",
        )
        assert request.await_count == 5
        request.reset_mock()
        other_group = self.v11.ids.create_id(make_group_source(area="a", channel="other")).number
        for params in (
            {"group_id": group, "message": [quote]},
            {"group_id": group, "message": [quote, quote, text]},
            {"group_id": group, "message": "[CQ:reply,id=invalid]ok"},
            {"group_id": other_group, "message": [quote, text]},
            {"group_id": group, "message": cq},
            {"user_id": peer, "message": [quote, text]},
            {"user_id": self.v11.ids.user_id("other"), "message": cq},
        ):
            assert (await self.v11.call_action("send_msg", params))["retcode"] == 1400
        self.v11.store.cleanup(0)
        assert (await self.v11.call_action("send_msg", {"user_id": peer, "message": cq}))["retcode"] == 1400
        request.assert_not_awaited()

    async def test_reply_events_keep_original_id_and_author_with_or_without_prior_event(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid=uid, name="bot"))
        for code, area, channel in ((9, "a", "c"), (7, "", "s")):
            original = {"messageId": "1", "area": area, "channel": channel, "person": uid, "text": "original"}
            if code == 7:
                original["target"] = "peer"
            data = {"messageId": "2", "area": area, "channel": channel, "person": "peer",
                    "text": "answer", "referenceMessageId": "1", "referenceMessage": original}
            answer = self.bot.parser.parse({"event": code, "body": {"data": data}})
            first11 = await self.v11.emit_event(answer)
            first12 = await self.v12.emit_event(answer)
            ref11 = first11["message"][0]["data"]["id"]
            ref12 = first12["message"][0]["data"]["message_id"]
            info = await self.v11.get_msg({"message_id": ref11})
            assert info["sender"]["user_id"] == self.v11.self_id
            assert info["message"] == [{"type": "text", "data": {"text": "original"}}]
            assert self.v12.store.get(ref12).oopz_message_id == "1"
            event = self.bot.parser.parse({"event": code, "body": {"data": original}})
            assert str((await self.v11.emit_event(event))["message_id"]) == ref11
            assert (await self.v12.emit_event(event))["message_id"] == ref12
            answer.message.reference_message = None
            for adapter, first, ref in (
                (self.v11, first11, {"id": ref11}),
                (self.v12, first12, {"message_id": ref12, "user_id": self.v12.self_id}),
            ):
                second = await adapter.emit_event(answer)
                assert first["message"] == second["message"] == [
                    {"type": "reply", "data": ref}, {"type": "text", "data": {"text": "answer"}},
                ]
            assert first12["alt_message"] == "answer"
            for adapter in (self.v11, self.v12):
                adapter.store.cleanup(0)
                unlinked = await adapter.emit_event(answer)
                assert unlinked["message"] == [{"type": "text", "data": {"text": "answer"}}]

    async def test_private_reply_requires_both_participants_after_switching_accounts(self) -> None:
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer"))
        incoming = self.bot.parser.parse({"event": 7, "body": {"data": {
            "person": "peer", "channel": "old-session", "messageId": "original", "text": "hi",
        }}})
        other = OopzBot(replace(self.bot.config, person_uid="other"))
        request = other.messages._request_data = AsyncMock()
        for old, action, key, code in (
            (self.v11, "send_private_msg", "id", 1400),
            (self.v12, "send_message", "message_id", 10003),
        ):
            original = await old.emit_event(incoming)
            current = type(old)(other, "other", db_path=old.store.db_path)
            target = current.ids.user_id("peer") if old is self.v11 else "peer"
            result = await current.call_action(action, {
                "detail_type": "private", "user_id": target, "message": [
                    {"type": "reply", "data": {key: original["message_id"]}},
                    {"type": "text", "data": {"text": "answer"}},
                ],
            })
            assert result["retcode"] == code and "same conversation" in result["message"]
        request.assert_not_awaited()

    async def test_v11_edit_without_author_preserves_reply_sender(self) -> None:
        self.bot.messages._request_data = AsyncMock(return_value={"messageId": "1"})
        sent = await self.v11.send_group_msg({"group_id": 1, "area": "a", "channel_id": "c", "message": "one"})
        data = {"area": "a", "channel": "c", "messageId": "1", "text": "edited"}
        edit = await self.v11.emit_event(self.bot.parser.parse({"event": 57, "body": {"data": data}}))
        assert edit["user_id"] == 0
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer"))
        reply = await self.v11.emit_event(self.bot.parser.parse({"event": 9, "body": {"data": {
            "area": "a", "channel": "c", "messageId": "2", "person": "peer",
            "text": "answer", "referenceMessageId": "1",
        }}}))
        ref_id = reply["message"][0]["data"]["id"]
        assert int(ref_id) == sent["message_id"]
        original = await self.v11.get_msg({"message_id": ref_id})
        assert original["sender"]["user_id"] == self.v11.self_id
        assert original["message"] == [{"type": "text", "data": {"text": "edited"}}]

    async def test_v11_inline_reference_completes_author_without_replacing_an_edit(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer"))
        for code, edit_code, area, channel, target in ((9, 57, "a", "c", ""), (7, 56, "", "s", "peer")):
            location = {"area": area, "channel": channel}
            edit = {**location, "messageId": "1", "text": "edited"}
            original = {**edit, "person": uid, "target": target, "text": "original"}
            answer = {**location, "messageId": "2", "person": "peer", "text": "answer",
                      "referenceMessageId": "1", "referenceMessage": original}
            edited = await self.v11.emit_event(self.bot.parser.parse({"event": edit_code, "body": {"data": edit}}))
            assert edited["user_id"] == 0
            reply = await self.v11.emit_event(self.bot.parser.parse({"event": code, "body": {"data": answer}}))
            mid = reply["message"][0]["data"]["id"]
            assert mid == str(edited["message_id"])
            info = await self.v11.get_msg({"message_id": mid})
            assert info["sender"]["user_id"] == self.v11.self_id
            assert info["message"] == [{"type": "text", "data": {"text": "edited"}}]
            assert self.v11.store.get(mid).target == target

    async def test_v11_reply_uses_fresh_original_when_stored_content_is_unavailable(self) -> None:
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer"))
        mid = self.v11.ids.message_id(area="a", channel="c", message_id="1", private=False)
        self.v11.store.save(MessageRecord(str(mid), "1", "group", area="a", channel="c",
                                         user_id=self.bot.config.person_uid, raw={"message": "[CQ:at,qq=all]"}))
        data = {"area": "a", "channel": "c", "messageId": "2", "person": "peer",
                "text": "answer", "referenceMessageId": "1"}
        answer = self.bot.parser.parse({"event": 9, "body": {"data": data}})
        assert (await self.v11.emit_event(answer))["message"] == [{"type": "text", "data": {"text": "answer"}}]
        original = {"messageId": "1", "person": self.bot.config.person_uid, "text": "from platform"}
        data.update(messageId="3", referenceMessage=original)
        reply = await self.v11.emit_event(self.bot.parser.parse({"event": 9, "body": {"data": data}}))
        assert reply["message"][0] == {"type": "reply", "data": {"id": str(mid)}}
        info = await self.v11.get_msg({"message_id": mid})
        assert info["message"] == [{"type": "text", "data": {"text": "from platform"}}]

    async def test_v12_reference_without_author_waits_for_original_mapping(self) -> None:
        original = {"messageId": "1", "area": "a", "channel": "c", "text": "original"}
        reply = self.bot.parser.parse({"event": 9, "body": {"data": {
            "area": "a", "channel": "c", "messageId": "2", "person": "peer", "text": "answer",
            "referenceMessageId": "1", "referenceMessage": original,
        }}})
        first = await self.v12.emit_event(reply)
        assert first["message"] == [{"type": "text", "data": {"text": "answer"}}]
        event = self.bot.parser.parse({"event": 9, "body": {"data": {**original, "person": self.bot.config.person_uid}}})
        received = await self.v12.emit_event(event)
        linked = await self.v12.emit_event(reply)
        assert linked["message"][0] == {"type": "reply", "data": {
            "message_id": received["message_id"], "user_id": self.v12.self_id,
        }}
        assert self.v12.store.cleanup(0) == 2

    async def test_v11_channel_reference_after_login_id_change(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid=uid, name="bot"))
        original = {
            "area": "a", "channel": "c", "messageId": "1", "person": uid,
            "text": f"(met){uid}(met) (met)peer(met)", "mentionList": [{"person": uid}, {"person": "peer"}],
        }
        echo = await self.v11.emit_event(self.bot.parser.parse({"event": 9, "body": {"data": original}}))
        peer = self.v11.ids.user_id("peer")
        current = OneBotV11Adapter(self.bot, "music", db_path=self.v11.store.db_path)
        reply = await current.emit_event(self.bot.parser.parse({"event": 9, "body": {"data": {
            "area": "a", "channel": "c", "person": "peer", "messageId": "2", "text": "answer",
            "referenceMessageId": "1", "referenceMessage": original,
        }}}))
        mid = reply["message"][0]["data"]["id"]
        assert int(mid) == echo["message_id"]
        info = await current.get_msg({"message_id": mid})
        assert info["sender"] == {"user_id": current.self_id, "nickname": "bot"}
        assert [seg["data"]["qq"] for seg in info["message"]] == [current.self_id, peer]
        assert (await self.v11.get_msg({"message_id": mid}))["sender"] == echo["sender"]

    async def test_v11_sent_message_without_echo_keeps_its_author_after_account_switch(self) -> None:
        self.bot.messages._request_data = AsyncMock(return_value={"messageId": "1"})
        peer = self.v11.ids.user_id("another")
        sent = await self.v11.send_group_msg({
            "group_id": 1, "area": "a", "channel_id": "c",
            "message": f"[CQ:at,qq={self.v11.self_id}][CQ:at,qq={peer}][CQ:at,qq=all]",
        })
        next_bot = OopzBot(replace(self.bot.config, person_uid="another"))
        current = OneBotV11Adapter(next_bot, "music", db_path=self.v11.store.db_path)
        info = await current.get_msg(sent)
        author = current.ids.user_id(self.bot.config.person_uid)
        assert info["sender"]["user_id"] == author != current.self_id
        assert [seg["data"]["qq"] for seg in info["message"]] == [author, current.self_id, "all"]
        assert (await self.v11.get_msg(sent))["message"][0]["data"]["qq"] == self.v11.self_id

    async def test_v11_saved_mention_preserves_other_senders_and_live_event(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo(uid="peer", name="peer"))
        event = await self.v11.emit_event(self.bot.parser.parse({"event": 9, "body": {"data": {
            "person": "peer", "messageId": "m", "area": "a", "channel": "c",
            "text": f"(met){uid}(met) ping", "mentionList": [{"person": uid}],
        }}}))
        current = OneBotV11Adapter(self.bot, "music", db_path=self.v11.store.db_path)
        info = await current.get_msg({"message_id": event["message_id"]})
        assert info["sender"] == event["sender"]
        assert info["message"][0]["data"]["qq"] == current.self_id
        assert event["message"][0]["data"]["qq"] == self.v11.self_id

    async def test_v12_private_reference_after_login_id_change(self) -> None:
        original = {"channel": "session", "messageId": "1", "person": "peer", "text": "original"}
        frame = {"event": 7, "body": {"data": original}}
        old = await self.v12.emit_event(self.bot.parser.parse(frame))
        current = OneBotV12Adapter(self.bot, "music", db_path=self.v12.store.db_path)
        reply = await current.emit_event(self.bot.parser.parse({"event": 7, "body": {"data": {
            "person": "peer", "channel": "session", "messageId": "2", "text": "answer",
            "referenceMessageId": "1", "referenceMessage": original,
        }}}))
        reference = reply["message"][0]["data"]["message_id"]
        assert reference != old["message_id"]
        request = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "3"})
        await current.send_message({"detail_type": "private", "user_id": "peer", "message": reply["message"]})
        request.assert_awaited_once()
        body = request.await_args.kwargs["body"]["message"]
        assert (body["channel"], body["referenceMessageId"]) == ("session", "1")
        assert (await current.emit_event(self.bot.parser.parse(frame)))["message_id"] == reference
        assert self.v12.store.get(old["message_id"]).oopz_message_id == "1"

    async def test_v12_private_quote_supplies_recipient_for_recall_without_overwriting_edit(self) -> None:
        uid = self.bot.config.person_uid
        edit = {"channel": "s", "messageId": "1", "person": uid, "text": "edited"}
        event = self.bot.parser.parse({"event": 56, "body": {"data": edit}})
        echo = await self.v12.emit_event(event)
        mid = echo["message_id"]
        assert self.v12.store.get(mid).target == ""
        answer = await self.v12.emit_event(self.bot.parser.parse({"event": 7, "body": {"data": {
            "channel": "s", "messageId": "2", "person": "peer", "text": "answer",
            "referenceMessageId": "1", "referenceMessage": {**edit, "target": "peer", "text": "original"},
        }}}))
        assert answer["message"][0]["data"]["message_id"] == mid
        record = self.v12.store.get(mid)
        assert record.target == "peer" and record.raw == event.raw
        request = self.bot.messages._request_data = AsyncMock(return_value={"status": True})
        await self.v12.delete_message({"message_id": mid})
        request.assert_awaited_once()
        body = request.await_args.kwargs["body"]
        assert (body["channel"], body["target"], body["messageId"]) == ("s", "peer", "1")
        notice = await self.v12.emit_event(self.bot.parser.parse({
            "event": 6, "body": {"channel": "s", "messageId": "1"},
        }))
        assert notice["extra"]["oopz_target_id"] == "peer"

    async def test_v12_reply_uses_original_id_and_requires_a_known_mapping(self) -> None:
        request = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        params = {"detail_type": "channel", "guild_id": "a", "channel_id": "c"}
        sent = await self.v12.send_message({**params, "message": "hello"})
        reply = [
            {"type": "reply", "data": {"message_id": sent["message_id"]}},
            {"type": "mention", "data": {"user_id": "peer"}},
            {"type": "mention", "data": {"user_id": "peer"}},
            {"type": "at", "data": {"qq": "all"}},
        ]
        await self.v12.send_message({**params, "message": reply})
        body = request.await_args.kwargs["body"]["message"]
        assert body["referenceMessageId"] == "m"
        assert body["text"].count("(met)peer(met)") == 2
        assert body["isMentionAll"] and "(met)All(met)" in body["text"]
        assert [item["person"] for item in body["mentionList"]] == ["peer"]
        reply[0]["data"]["message_id"] = "oopz:missing"
        response = await self.v12.call_action("send_message", {**params, "message": reply})
        assert response["status"] == "failed"
        response = await self.v12.call_action("delete_message", {**params, "message_id": "oopz:missing"})
        assert response["status"] == "failed"
        assert request.await_count == 2

    async def test_v12_reply_stays_in_the_original_conversation(self) -> None:
        channel = {"detail_type": "channel", "guild_id": "a", "channel_id": "c"}
        private = {"detail_type": "private", "user_id": "peer"}
        request = self.bot.messages._request_data = AsyncMock(side_effect=[
            {"messageId": "1"}, {"sessionId": "s"}, {"messageId": "1"},
        ])
        group_msg = await self.v12.send_message({**channel, "message": "group"})
        direct_msg = await self.v12.send_message({**private, "message": "private"})

        async def reply(destination, original):
            return await self.v12.call_action("send_message", {**destination, "message": [
                {"type": "reply", "data": {"message_id": original["message_id"]}},
                {"type": "text", "data": {"text": "ok"}},
            ]})

        received = await self.v12.emit_event(self.bot.parser.parse({
            "event": 7, "body": {"data": {"person": "peer", "channel": "s", "messageId": "2"}},
        }))
        request.reset_mock()
        self.v12.store.save(MessageRecord("oopz:missing-session", "3", "private", user_id="peer"))
        missing = await reply(private, {"message_id": "oopz:missing-session"})
        assert missing["retcode"] == 10003 and "session" in missing["message"]
        for destination, original in (
            (channel, {"message_id": 12345678}),
            (private, {"message_id": direct_msg["original_message_id"]}),
            ({**channel, "channel_id": "elsewhere"}, group_msg),
            ({**channel, "guild_id": "another"}, group_msg),
            (channel, direct_msg),
            (private, group_msg),
            ({**private, "user_id": "another"}, direct_msg),
            ({**private, "user_id": "another"}, received),
        ):
            assert (await reply(destination, original))["retcode"] == 10003
        request.assert_not_awaited()
        request.side_effect = [{"messageId": "3"}, {"messageId": "4"}]
        for original, expected in ((direct_msg, "1"), (received, "2")):
            assert (await reply(private, original))["status"] == "ok"
            body = request.await_args.kwargs["body"]["message"]
            assert (body["channel"], body["target"], body["referenceMessageId"]) == ("s", "peer", expected)

        # 本人回显缺少收件人，只能通过会话 ID 确认对方。
        echo = await self.v12.emit_event(self.bot.parser.parse({
            "event": 7, "body": {"data": {"person": self.bot.config.person_uid, "channel": "s", "messageId": "5"}},
        }))
        request.side_effect = [{"sessionId": "other"}, {"sessionId": "s"}, {"messageId": "6"}]
        assert (await reply({**private, "user_id": "another"}, echo))["retcode"] == 10003
        assert (await reply(private, echo))["status"] == "ok"

    async def test_v12_alt_message_includes_mentions_and_images(self) -> None:
        event = await self.v12.emit_event(self.bot.parser.parse({
            "event": 9, "body": {"data": {
                "area": "a", "channel": "c", "person": "peer", "messageId": "m",
                "text": "hi (met)peer(met) ![IMAGEw12h8](/im/a.png)",
                "mentionList": [{"person": "peer"}],
                "attachments": [{"attachmentType": "IMAGE", "fileKey": "/im/a.png"}],
            }},
        }))
        assert event["alt_message"] == "hi@peer[图片]"

    async def test_v12_distinct_events_can_refer_to_one_message(self) -> None:
        data = {"area": "a", "channel": "c", "messageId": "m", "person": "peer"}
        events = []
        with patch("time.time_ns", return_value=100):
            for code, text in ((9, "new"), (57, "edit"), (57, "updated")):
                events.append(await self.v12.emit_event(self.bot.parser.parse({
                    "event": code, "body": {"data": {**data, "text": text}},
                })))
            events.append(await self.v12.emit_event(self.bot.parser.parse({"event": 8, "body": data})))
            events.append(await self.v12.emit_event(self.bot.parser.parse({"event": 6, "body": data})))
        assert len({event["id"] for event in events}) == 5
        assert len({event["message_id"] for event in events[:4]}) == 1

    async def test_v12_channel_notices_include_operator(self) -> None:
        for code, detail_type in ((64, "channel_create"), (15, "channel_delete")):
            notice = await self.v12.emit_event(self.bot.parser.parse({
                "event": code, "body": {"area": "a", "channel": "c"},
            }))
            assert notice["detail_type"] == detail_type
            assert notice["operator_id"] == ""

    async def test_private_delete_matches_received_message_with_custom_self_id(self) -> None:
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo.from_api({"uid": "peer"}))
        message = MessageEvent(
            event_name="message.private", event_type=7, is_private=True,
            message=Message(channel="session", person="peer", target=self.bot.config.person_uid, messageId="m", text="test"),
        )
        recall = MessageDeleteEvent(
            event_name="recall.private", event_type=6, channel="session", person="peer", messageId="m",
        )
        for adapter in (self.v11, self.v12):
            received = await adapter.emit_event(message)
            record = adapter.store.get(str(received["message_id"]))
            assert record.channel == "session"
            assert record.user_id == "peer"
            assert record.target == self.bot.config.person_uid
            deleted = await adapter.emit_event(recall)
            assert deleted["message_id"] == received["message_id"]
            assert deleted["extra"]["oopz_user_id"] == "peer"
            assert deleted["extra"]["oopz_target_id"] == self.bot.config.person_uid
            assert deleted["extra"]["oopz_channel_id"] == "session"
            if adapter is self.v11:
                assert received["extra"] == deleted["extra"]
                assert deleted["notice_type"] == "friend_recall"
            else:
                assert deleted["detail_type"] == "private_message_delete"
                assert deleted["user_id"] == "peer"

    async def test_private_sent_id_matches_self_echo_and_recall(self) -> None:
        uid = self.bot.config.person_uid
        self.bot.person.get_person_info = AsyncMock(return_value=UserInfo.from_api({"uid": uid}))
        user_id = self.v11.ids.createId(make_user_source("peer")).number
        message = MessageEvent(
            event_name="message.private", event_type=7, is_private=True,
            message=Message(channel="session", person=uid, target="peer", messageId="m", text="test"),
        )
        recall = MessageDeleteEvent(
            event_name="recall.private", event_type=6, channel="session", person=uid, messageId="m",
        )
        for adapter in (self.v11, self.v12):
            request = self.bot.messages._request_data = AsyncMock(side_effect=[
                {"sessionId": "session"}, {"messageId": "m"}, {"status": True},
            ])
            if adapter is self.v11:
                sent = await adapter.send_private_msg({"user_id": user_id, "message": "test"})
                delete = adapter.delete_msg
            else:
                sent = await adapter.send_message({"detail_type": "private", "user_id": "peer", "message": "test"})
                delete = adapter.delete_message
            assert request.await_count == 2
            await delete(sent)
            body = request.await_args.kwargs["body"]
            assert (body["channel"], body["target"], body["messageId"]) == ("session", "peer", "m")
            # 默认忽略自己的消息，也能从发送记录找到收件人。
            notice = await adapter.emit_event(recall)
            assert notice["extra"]["oopz_target_id"] == "peer"
            echo = await adapter.emit_event(message)
            assert sent["message_id"] == echo["message_id"] == notice["message_id"]
            # 私信编辑回显可能只带会话与作者。仍须保留发送记录中的收件人。
            edited = await adapter.emit_event(self.bot.parser.parse({
                "event": 56, "body": {"data": {
                    "area": "a", "channel": "session", "person": uid, "messageId": "m", "text": "edit",
                }},
            }))
            assert edited["message_id"] == sent["message_id"]
            assert (await adapter.emit_event(recall))["extra"]["oopz_target_id"] == "peer"

    async def test_missing_private_session_id_stops_before_sending(self) -> None:
        user_id = self.v11.ids.createId(make_user_source("peer")).number
        for send, params in (
            (self.v11.send_private_msg, {"user_id": user_id}),
            (self.v12.send_message, {"detail_type": "private", "user_id": "peer"}),
        ):
            request = self.bot.messages._request_data = AsyncMock(return_value={})
            with self.assertRaises(OopzApiError):
                await send({**params, "message": "test"})
            request.assert_awaited_once()

    async def test_v12_upload_file_reuses_image_in_send_message(self) -> None:
        path = self.root / "cover.png"
        PillowImage.new("RGB", (32, 16)).save(path)
        content = path.read_bytes()
        media = self.bot.media
        media._download_image = AsyncMock(return_value=content)
        media.transport.request_raw = AsyncMock(return_value=SimpleNamespace(status_code=200))
        send = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        url = "https://example.test/cover.png"
        for source, value in (("path", str(path)), ("data", base64.b64encode(content).decode()), ("url", url)):
            key = f"/im/{source}.png"
            media._request_data = AsyncMock(return_value={
                "file": key, "url": url, "signedUrl": "https://example.test/upload",
            })
            result = await self.v12.call_action("upload_file", {"type": source, source: value, "name": path.name})
            assert result["data"] == {"file_id": key}
            await self.v12.send_message({
                "detail_type": "channel", "guild_id": "a", "channel_id": "c",
                "message": [{"type": "image", "data": result["data"]}],
            })
            assert send.await_args.kwargs["body"]["message"]["text"] == f"![IMAGEw32h16]({key})"
            media._request_data.assert_awaited_once()
        media._download_image.assert_awaited_once_with(url)
        assert [call.kwargs["data"] for call in media.transport.request_raw.await_args_list] == [content] * 3

    async def test_large_image_upload_over_http_and_both_websocket_directions(self) -> None:
        path = self.root / "large.png"
        PillowImage.new("RGB", (1200, 900)).save(path, compress_level=0)
        payload = json.dumps({"action": "upload_file", "params": {
            "name": path.name, "type": "data", "data": base64.b64encode(path.read_bytes()).decode(),
        }})
        assert len(payload) > 4 * 1024 * 1024
        media = self.bot.media
        media._request_data = AsyncMock(return_value={
            "file": "/im/large.png", "url": "https://example.test/large.png", "signedUrl": "https://example.test/upload",
        })
        media.transport.request_raw = AsyncMock(return_value=SimpleNamespace(status_code=200))
        reverse_result = asyncio.get_running_loop().create_future()

        async def reverse(request):
            ws = web.WebSocketResponse(protocols=("12.oopz_sdk",))
            await ws.prepare(request)
            await ws.send_str(payload)
            reverse_result.set_result(await ws.receive_json())
            await ws.receive()
            return ws

        app = web.Application()
        app.router.add_get("/", reverse)
        expected = {"file_id": "/im/large.png"}
        async with TestServer(app) as peer, ClientSession(raise_for_status=True) as client:
            server = OneBotV12Server(self.v12, OneBotV12ServerConfig(
                port=0, send_connect_event=False, ws_reverse_urls=[str(peer.make_url("/"))],
            ))
            await server.start()
            try:
                base = f"http://127.0.0.1:{server.runner.addresses[0][1]}/onebot/v12"
                assert (await asyncio.wait_for(reverse_result, 5))["data"] == expected
                async with client.post(base, data=payload, headers={"Content-Type": "application/json"}) as response:
                    assert (await response.json())["data"] == expected
                async with client.ws_connect(base) as ws:
                    await ws.send_str(payload)
                    assert (await ws.receive_json(timeout=5))["data"] == expected
                    await ws.send_json({"action": "get_status", "params": {}})
                    assert (await ws.receive_json(timeout=2))["status"] == "ok"
            finally:
                await server.stop()
        assert media.transport.request_raw.await_count == 3

    async def test_gif_upload_uses_image_content_instead_of_dimensions_or_plugin_filename(self) -> None:
        path = self.root / "clip.gif"
        PillowImage.new("RGB", (12, 8), "red").save(
            path, save_all=True, append_images=[PillowImage.new("RGB", (12, 8), "blue")], duration=100,
        )
        media = self.bot.media
        content = path.read_bytes()
        encoded = base64.b64encode(content).decode()
        media._download_image = AsyncMock(return_value=content)
        media._request_data = AsyncMock(return_value={
            "file": "/im/clip.gif", "url": "https://example.test/clip.gif", "signedUrl": "https://example.test/upload",
        })
        media.transport.request_raw = AsyncMock(return_value=SimpleNamespace(status_code=200))
        request = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        url = "https://example.test/clip"
        for source, value in (("url", url), ("data", encoded), ("path", str(path))):
            uploaded = await self.v12.upload_file({"type": source, "name": "image.png", source: value})
            await self.v12.send_message({
                "detail_type": "channel", "guild_id": "a", "channel_id": "c",
                "message": [{"type": "image", "data": uploaded}],
            })
        for file in (url, "base64://" + encoded):
            await self.v11.send_group_msg({
                "group_id": 1, "area": "a", "channel_id": "c",
                "message": [{"type": "image", "data": {"file": file, "width": 12, "height": 8}}],
            })
        assert request.await_count == media._request_data.await_count == 5
        assert media._download_image.await_count == 2
        for ticket, send in zip(media._request_data.await_args_list, request.await_args_list):
            assert ticket.kwargs["body"]["ext"] == ".gif"
            attachment, = send.kwargs["body"]["message"]["attachments"]
            assert attachment["animated"] is True
            assert attachment["displayName"] == "image.gif"
            assert (attachment["width"], attachment["height"]) == (12, 8)

        resolved = await media.resolve_image(Image(file_key="/im/unseen.gif", url=url))
        assert resolved.animated and resolved.file_size == len(content)
        assert (await media.upload_bytes(content, "IMAGE", ".gif")).animated

    async def test_v12_invalid_upload_does_not_request_ticket(self) -> None:
        self.bot.media._request_data = AsyncMock()
        self.bot.media._download_image = AsyncMock()
        for params in (
            {"type": "data", "data": "not base64"},
            {"type": "url", "url": "relative.png"}, {"type": "url", "url": "https://"},
            {"type": "url", "url": "file:///cover.png"},
            {"type": "path", "path": []}, {"type": "url"}, {"type": "unknown"},
        ):
            result = await self.v12.call_action("upload_file", {"name": "cover.png", **params})
            assert result["retcode"] == 10003
        self.bot.media._request_data.assert_not_awaited()
        self.bot.media._download_image.assert_not_awaited()

    async def test_upload_then_reuse_key_without_download(self) -> None:
        path = self.root / "cover.png"
        PillowImage.new("RGB", (32, 16)).save(path)
        media = self.bot.media
        media._request_data = AsyncMock(return_value={
            "file": "/im/cover.png", "url": "https://example.test/cover.png",
            "signedUrl": "https://example.test/upload",
        })
        media.transport.request_raw = AsyncMock(return_value=SimpleNamespace(status_code=200, content=path.read_bytes()))
        with self.assertRaisesRegex(ValueError, "image_size"):
            await media.upload_bytes(path.read_bytes(), file_type="IMAGE", ext="png", image_size=(-1, 0))
        media._request_data.assert_not_awaited()
        uploaded = await media.upload_file(path, file_type="image", ext="png")
        assert media._request_data.await_args.kwargs["body"]["type"] == "IMAGE"
        parts = from_v11_message(f"[CQ:image,file={uploaded.file_key}]")
        text, _ = await self.bot.messages._prepare_message_content(*parts)
        assert text == "![IMAGEw32h16](/im/cover.png)"
        assert [call.args[0] for call in media.transport.request_raw.await_args_list] == ["PUT"]

    async def test_duplicate_start_keeps_active_bot_and_servers(self) -> None:
        server = AsyncMock()
        self.bot.add_adapter_server(server)
        self.bot.config.warmup_self_identity = False
        self.bot.ws.transport = AsyncMock(closed=False)
        ready, stopped = asyncio.Event(), asyncio.Event()

        async def gateway():
            await self.bot._handle_ws_message(json.dumps({"event": 1, "body": "{}"}))
            ready.set()
            await stopped.wait()

        self.bot.ws.start = gateway
        self.bot.ws.stop = AsyncMock(side_effect=stopped.set)
        first = asyncio.create_task(self.bot.start())
        try:
            await asyncio.wait_for(ready.wait(), 2)
            with self.assertRaisesRegex(RuntimeError, "already running"):
                await asyncio.wait_for(self.bot.run(), 2)
            assert self.bot.is_ready()
            server.start.assert_awaited_once()
            server.stop.assert_not_awaited()
        finally:
            await self.bot.stop()
            await first
        server.stop.assert_awaited_once()

    async def test_stop_during_dispatch_skips_remaining_stages(self) -> None:
        frame = json.dumps({"event": 9, "body": {"data": {"person": "peer", "messageId": "m"}}})
        for stage in ("adapter", "raw"):
            bot = OopzBot(make_config())
            bot.config.warmup_self_identity = False
            bot.ws.transport = AsyncMock(closed=False)
            bot.ws.transport.recv.side_effect = [frame]
            later = AsyncMock()
            message = AsyncMock()
            bot.on_message(message)
            if stage == "adapter":
                bot.add_adapter(SimpleNamespace(emit_event=lambda event, owner=bot: owner.stop()))
                bot.add_adapter(later)
                bot.on_raw_event(later)
            else:
                bot.on_raw_event(lambda ctx, event: ctx.bot.stop())
            await asyncio.wait_for(bot.run(), 2)
            later.emit_event.assert_not_awaited()
            later.assert_not_awaited()
            message.assert_not_awaited()

    async def test_cancel_start_stops_refresh_and_allows_restart(self) -> None:
        bot = OopzBot(make_config(), auth_relogin=AsyncMock())
        on_close = AsyncMock()
        bot.on_close(on_close)
        bot.config.warmup_self_identity = False
        waiting = asyncio.Event()

        async def receive():
            waiting.set()
            await asyncio.Event().wait()

        bot.ws.transport = AsyncMock()
        bot.ws.transport.recv.side_effect = receive
        task = asyncio.create_task(bot.start())
        await asyncio.wait_for(waiting.wait(), 2)
        refresh = bot.ws._refresh_task
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        assert refresh.done()
        assert on_close.await_args.args[1]["reconnecting"] is False

        @bot.on_ready
        async def ready(ctx):
            await bot.stop()

        bot.ws.transport.recv.side_effect = [json.dumps({"event": 1, "body": "{}"})]
        await asyncio.wait_for(bot.start(), 2)
        assert bot.ws.transport.connect.await_count == 2

    @asynccontextmanager
    async def _v12_webhook(self, handler):
        app = web.Application()
        app.router.add_post("/", handler)
        async with TestServer(app) as target:
            config = OneBotV12ServerConfig(
                enable_http=False, enable_ws=False, webhook_urls=[str(target.make_url("/"))],
            )
            self.bot.add_adapter(self.v12, server=OneBotV12Server(self.v12, config))
            self.bot.config.warmup_self_identity = False
            self.bot.ws.transport = AsyncMock(closed=False)
            yield self.bot

    async def test_cancel_start_rejects_actions_from_offline_webhook(self) -> None:
        waiting = asyncio.Event()
        states = []

        async def webhook(request):
            event = await request.json()
            if event["detail_type"] == "status_update":
                states.append(event["status"]["good"])
                if not states[-1]:
                    return web.json_response([{"action": "get_self_info", "params": {}}])
            return web.Response(status=204)

        async def receive():
            if not states:
                return json.dumps({"event": 1, "body": {}})
            waiting.set()
            await asyncio.Event().wait()

        async with self._v12_webhook(webhook):
            self.bot.ws.transport.recv.side_effect = receive
            self.bot.person.get_self_detail = AsyncMock()
            running = asyncio.create_task(self.bot.start())
            await asyncio.wait_for(waiting.wait(), 2)
            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await running
            assert states == [True, False]
            self.bot.person.get_self_detail.assert_not_awaited()
            assert not self.bot.is_stopping()

    async def test_stopping_gateway_keeps_services_for_pending_commands(self) -> None:
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.return_value = json.dumps({"event": 1, "body": {}})
        bot.voice.close = AsyncMock()
        server = AsyncMock()
        bot.add_adapter_server(server)

        @bot.on_ready
        async def stop_ingress(ctx):
            await bot.ws.stop()

        try:
            await asyncio.wait_for(bot.run(), 2)
            assert not bot.is_ready()
            assert not bot.rest.transport._client_session.closed
            bot.voice.close.assert_not_awaited()
            server.stop.assert_not_awaited()
        finally:
            await bot.stop()
        bot.voice.close.assert_awaited_once()
        server.stop.assert_awaited_once()
        assert bot.rest.transport._client_session.closed

    async def test_stop_skips_remaining_ready_handlers_but_delivers_close(self) -> None:
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.return_value = json.dumps({"event": 1, "body": {}})
        later, offline, closed = AsyncMock(), AsyncMock(), AsyncMock()
        bot.on_ready(lambda ctx: ctx.bot.stop())
        bot.on_ready(later)
        bot.on("offline")(offline)
        bot.on_close(closed)
        await asyncio.wait_for(bot.run(), 2)
        later.assert_not_awaited()
        offline.assert_awaited_once()
        closed.assert_awaited_once()
        assert not bot.is_stopping()

    async def test_run_waits_for_external_stop_and_rejects_new_actions(self) -> None:
        ready, gateway_closed, leaving, release = (asyncio.Event() for _ in range(4))
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)

        async def gateway():
            await bot._handle_ws_message(json.dumps({"event": 1, "body": {}}))
            ready.set()
            await gateway_closed.wait()

        async def leave():
            leaving.set()
            await release.wait()

        bot.ws.start = gateway
        bot.ws.stop = AsyncMock(side_effect=gateway_closed.set)
        bot.voice.close = leave
        running = asyncio.create_task(bot.run())
        await asyncio.wait_for(ready.wait(), 2)
        shutdown = asyncio.create_task(bot.stop())
        try:
            await asyncio.wait_for(leaving.wait(), 2)
            for adapter in (self.v11, self.v12):
                assert not (await adapter.call_action("get_status"))["data"]["good"]
                result = await adapter.call_action("get_version", echo=7)
                assert result["status"] == "failed" and result["echo"] == 7
            assert not running.done()
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(shutdown, running), 2)
        assert bot.rest.transport._client_session.closed

    async def test_voice_auth_failure_interrupts_event_handler(self) -> None:
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.return_value = json.dumps({"event": 1, "body": {}})
        waiting = asyncio.Event()
        error = OopzAuthError("voice callback")

        @bot.on_raw_event
        async def handle(ctx, event):
            waiting.set()
            await asyncio.Event().wait()

        running = asyncio.create_task(bot.start())
        await asyncio.wait_for(waiting.wait(), 2)
        await bot._handle_voice_auth_error(error)
        with self.assertRaises(OopzAuthError) as raised:
            await asyncio.wait_for(running, 2)
        assert raised.exception is error
        assert bot.rest.transport._client_session.closed

    async def test_voice_auth_error_and_cancel_preserve_first_error_and_offline_handlers(self) -> None:
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.return_value = json.dumps({"event": 1, "body": {}})
        ready, reporting, offline, release = (asyncio.Event() for _ in range(4))
        error = OopzAuthError("voice callback")
        errors = []

        @bot.on_error
        async def report(ctx, exc):
            errors.append(exc)
            reporting.set()
            await offline.wait()

        @bot.on_ready
        async def online(ctx):
            ready.set()
            await asyncio.Event().wait()

        @bot.on("offline")
        async def cleanup(ctx, event):
            offline.set()
            await release.wait()

        async def voice_error(first):
            if first is asyncio.CancelledError:
                await offline.wait()
            await bot._handle_voice_auth_error(error)

        last = AsyncMock()
        bot.on("offline")(last)
        for first in (asyncio.CancelledError, OopzAuthError):
            for event in (ready, reporting, offline, release):
                event.clear()
            running = asyncio.create_task(bot.start())
            await asyncio.wait_for(ready.wait(), 2)
            auth = asyncio.create_task(voice_error(first))
            if first is OopzAuthError:
                await asyncio.wait_for(reporting.wait(), 2)
            running.cancel()
            await asyncio.wait_for(offline.wait(), 2)
            await asyncio.wait_for(auth, 2)
            release.set()
            with self.assertRaises(first):
                await asyncio.wait_for(running, 2)
        assert errors == [error, error]
        assert last.await_count == 2

    async def test_restart_after_gateway_callback_auth_error(self) -> None:
        self.bot.config.warmup_self_identity = False
        transport = self.bot.ws.transport = AsyncMock(closed=False)
        transport.recv.return_value = json.dumps({"event": 1, "body": {}})
        report = AsyncMock(side_effect=OopzAuthError("cannot report"))
        self.bot.on_error(report)

        @self.bot.on_ready
        async def ready(ctx):
            if transport.connect.await_count == 1:
                raise OopzAuthError("expired")
            await self.bot.stop()

        with self.assertRaisesRegex(OopzAuthError, "expired"):
            await self.bot.start()
        report.assert_awaited_once()
        await asyncio.wait_for(self.bot.start(), 2)
        assert transport.connect.await_count == 2

    async def test_v12_webhook_ignores_empty_responses_and_runs_actions_in_order(self) -> None:
        actions = [{"action": "get_status", "params": {}}, {"action": "get_version", "params": {}}]
        responses = [
            web.Response(), web.Response(text=" \n"), web.Response(content_type="application/json"),
            web.Response(status=204), web.json_response(actions),
        ]

        async def webhook(request):
            return responses[int(request.match_info["index"])]

        app = web.Application()
        app.router.add_post("/{index}", webhook)
        async with TestServer(app) as target:
            server = OneBotV12Server(self.v12)
            server.config.enable_http = server.config.enable_ws = False
            server.config.webhook_urls = [str(target.make_url(f"/{i}")) for i in range(len(responses))]
            await server.start()
            try:
                with patch.object(self.v12, "call_action", wraps=self.v12.call_action) as call:
                    with self.assertNoLogs("oopz_sdk.adapters.onebot.v12.server", level="WARNING"):
                        await self.v12._send_status_update(None)
                    assert [item.args[0] for item in call.await_args_list] == ["get_status", "get_version"]
            finally:
                await server.stop()

    async def test_stop_interrupts_pending_http_posts(self) -> None:
        async def webhook(request):
            paths.append(request.path)
            entered.set()
            await release.wait()
            return web.Response(status=204)

        app = web.Application()
        app.router.add_post("/{name}", webhook)
        async with TestServer(app) as target:
            urls = [str(target.make_url(path)) for path in ("/slow", "/next")]
            v11 = OneBotV11Server(self.v11)
            v11.config.http_post_urls = urls
            v12 = OneBotV12Server(self.v12)
            v12.config.webhook_urls = urls
            for server in (v11, v12):
                paths = []
                entered, release = asyncio.Event(), asyncio.Event()
                server.config.enable_http = server.config.enable_ws = False
                await server.start()
                with self.assertNoLogs("oopz_sdk.adapters.onebot", level="WARNING"):
                    sending = asyncio.create_task(server.broadcast_event({"type": "meta"}))
                    try:
                        await asyncio.wait_for(entered.wait(), 2)
                        await asyncio.wait_for(server.stop(), 2)
                    finally:
                        release.set()
                    await asyncio.wait_for(sending, 2)
                    assert paths == ["/slow"]

    async def test_stop_while_ws_is_busy_discards_late_http_responses(self) -> None:
        async def webhook(request):
            paths.append(request.path)
            posted.set()
            await respond.wait()
            return web.json_response(response)

        async def busy_status(params):
            querying.set()
            await finish.wait()
            return {"good": True}

        app = web.Application()
        app.router.add_post("/{name}", webhook)
        async with TestServer(app) as target, ClientSession() as client:
            urls = [str(target.make_url(path)) for path in ("/first", "/next")]
            v11 = OneBotV11Server(self.v11)
            v11.config.http_post_urls = urls
            v12 = OneBotV12Server(self.v12)
            v12.config.webhook_urls = urls
            for server, path, response in (
                (v11, "/", {"reply": "late"}),
                (v12, "/onebot/v12", [{"action": "get_version", "params": {}}]),
            ):
                paths = []
                posted, respond = asyncio.Event(), asyncio.Event()
                querying, finish = asyncio.Event(), asyncio.Event()
                server.adapter._actions["get_status"] = busy_status
                server.config.send_connect_event = False
                server.config.port = 0
                await server.start()
                self.addAsyncCleanup(server.stop)
                url = f"http://127.0.0.1:{server.runner.addresses[0][1]}{path}"
                with self.assertNoLogs("aiohttp.server", level="ERROR"):
                    async with client.ws_connect(url, autoclose=False) as ws:
                        await ws.send_json({"action": "get_status", "params": {}})
                        await asyncio.wait_for(querying.wait(), 2)
                        event = {"message_type": "group", "group_id": 1}
                        posting = asyncio.create_task(server.broadcast_event(event))
                        await asyncio.wait_for(posted.wait(), 2)
                        if server is v12:
                            await ws.receive_json(timeout=2)
                        stopping = asyncio.create_task(server.stop())
                        try:
                            # 服务端在等关闭握手，此时上报请求仍能正常返回。
                            assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                            async with client.post(url.rstrip("/") + "/get_version", json={}) as late:
                                assert late.status == 503
                            with patch.object(server.adapter, "call_action", new_callable=AsyncMock) as call:
                                respond.set()
                                await asyncio.wait_for(posting, 2)
                                await server.broadcast_event(event)
                                assert paths == ["/first"]
                                call.assert_not_awaited()
                        finally:
                            respond.set()
                            finish.set()
                            await ws.close()
                            await asyncio.wait_for(stopping, 2)

    async def test_restart_during_close_handshake_releases_previous_listener(self) -> None:
        async with ClientSession() as client:
            for server, path in ((OneBotV11Server(self.v11), "/"), (OneBotV12Server(self.v12), "/onebot/v12")):
                for cancel in (False, True):
                    busy, release = asyncio.Event(), asyncio.Event()

                    async def action(params):
                        busy.set()
                        await release.wait()

                    server.adapter._actions["slow"] = action
                    server.config.send_connect_event = False
                    server.config.port = 0
                    await server.start()
                    self.addAsyncCleanup(server.stop)
                    old_session, old_runner = server._session, server.runner
                    server.config.port = port = old_runner.addresses[0][1]
                    url = f"http://127.0.0.1:{port}{path}"
                    async with client.ws_connect(url, autoclose=False) as ws:
                        await ws.send_json({"action": "slow", "params": {}})
                        await asyncio.wait_for(busy.wait(), 2)
                        stopping = asyncio.create_task(server.stop())
                        try:
                            assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
                            restart = asyncio.create_task(server.start())
                            if cancel:
                                stopping.cancel()
                            await asyncio.sleep(0)
                        finally:
                            release.set()
                            await ws.close()
                        results = await asyncio.wait_for(
                            asyncio.gather(stopping, restart, return_exceptions=True), 3,
                        )
                        assert (isinstance(results[0], asyncio.CancelledError) if cancel else results[0] is None)
                        assert results[1] is None
                        assert old_session.closed and not old_runner.addresses
                        async with client.get(url.rstrip("/") + "/get_status") as response:
                            assert (await response.json())["status"] == "ok"
                    await server.stop()

    def test_v11_quick_actions_use_message_context_in_order(self) -> None:
        event = {"message_type": "group", "group_id": 5, "user_id": 7, "message_id": 9}
        text = json.dumps({"reply": "ok", "delete": True, "ban": True, "ban_duration": 60, "kick": True})
        ok = {"type": "text", "data": {"text": "ok"}}
        at = {"type": "at", "data": {"qq": 7}}
        assert list(OneBotV11Server._quick_actions(event, text)) == [
            ("send_group_msg", {"group_id": 5, "message": [at, ok]}),
            ("delete_msg", {"message_id": 9}),
            ("set_group_ban", {"group_id": 5, "user_id": 7, "duration": 60}),
            ("set_group_kick", {"group_id": 5, "user_id": 7, "reject_add_request": False}),
        ]
        event = {"message_type": "private", "user_id": 7, "message_id": 9}
        assert list(OneBotV11Server._quick_actions(event, text)) == [
            ("send_private_msg", {"user_id": 7, "message": [ok]}),
            ("delete_msg", {"message_id": 9}),
        ]
        for kind in ("private", "group"):
            event.update(message_type=kind, group_id=5)
            empty_text = {"type": "text", "data": {"text": ""}}
            styled = {"type": "text", "data": {"text": "", "style": "plain"}}
            quote = {"type": "reply", "data": {"id": "9"}}
            for empty in (
                None, "", [], empty_text, [empty_text], {**empty_text, "id": "1"}, [styled, empty_text],
                "[CQ:reply,id=9]", quote, [quote, styled],
            ):
                op = json.dumps({"reply": empty, "delete": True})
                assert list(OneBotV11Server._quick_actions(event, op)) == [("delete_msg", {"message_id": 9})]

    async def test_v11_quick_reply_preserves_literal_text_and_array_segments(self) -> None:
        group = self.v11.ids.create_id(make_group_source(area="a", channel="c")).number
        event = {"message_type": "group", "group_id": group, "user_id": self.v11.ids.user_id("peer")}
        request = self.bot.messages._request_data = AsyncMock(return_value={"messageId": "m"})
        for op, text in (
            ({"reply": "[CQ:at,qq=all]", "auto_escape": "false"}, " (met)peer(met)  (met)All(met) "),
            ({"reply": "[CQ:at,qq=all]", "auto_escape": True}, " (met)peer(met) [CQ:at,qq=all]"),
            ({"reply": [{"type": "text", "data": {"text": "ok"}}]}, " (met)peer(met) ok"),
            ({"reply": "ok", "at_sender": False}, "ok"),
        ):
            (action, params), = OneBotV11Server._quick_actions(event, json.dumps(op))
            assert (await self.v11.call_action(action, params))["status"] == "ok"
            assert request.await_args.kwargs["body"]["message"]["text"] == text

    async def test_v11_ban_distinguishes_default_from_explicit_zero(self) -> None:
        group = self.v11.ids.create_id(make_group_source(area="a", channel="c")).number
        member = {"group_id": group, "user_id": self.v11.ids.user_id("peer")}
        request = self.bot.moderation._request_data = AsyncMock(return_value=True)
        await self.v11.set_group_ban(member)
        assert request.await_args.kwargs["params"]["intervalId"] == "3"
        event = {"message_type": "group", **member}
        (_, params), = OneBotV11Server._quick_actions(event, '{"ban": true, "ban_duration": 0}')
        await self.v11.set_group_ban(params)
        assert request.await_args.args[1].endswith("/recoverText")

    async def test_v11_friend_quick_action_only_responds_to_explicit_decision(self) -> None:
        event = {"request_type": "friend", "flag": "oopz_friend_request:1:peer"}
        assert not list(OneBotV11Server._quick_actions(event, '{}'))
        (action, params), = OneBotV11Server._quick_actions(event, '{"approve": false, "remark": "peer"}')
        respond = self.bot.person.post_friendship_response = AsyncMock(return_value=OperationResult(ok=True))
        remark = self.bot.person.set_user_remark_name = AsyncMock()
        for bad in ("invalid", "", 2, None, []):
            result = await self.v11.call_action(action, {**params, "approve": bad})
            assert result["retcode"] == 1400
        result = await self.v11.call_action(action, {"flag": event["flag"], "remark": ["peer"]})
        assert result["retcode"] == 1400
        respond.assert_not_awaited()
        await self.v11.call_action(action, params)
        respond.assert_awaited_once_with("peer", 1, False)
        remark.assert_not_awaited()
        await self.v11.call_action(action, {"flag": event["flag"]})
        respond.assert_awaited_with("peer", 1, True)

    async def test_restart_between_returned_actions_skips_remaining_actions(self) -> None:
        async def webhook(request):
            return web.json_response(response)

        async def restart(*args, **kwargs):
            await server.stop()
            await server.start()
            return {"status": "ok"}

        app = web.Application()
        app.router.add_post("/", webhook)
        async with TestServer(app) as target:
            v11 = OneBotV11Server(self.v11)
            v12 = OneBotV12Server(self.v12)
            v11.config.http_post_urls = v12.config.webhook_urls = [str(target.make_url("/"))]
            for server, response, first in (
                (v11, {"reply": "hi", "delete": True}, "send_group_msg"),
                (v12, [{"action": "get_status", "params": {}}, {"action": "get_version", "params": {}}], "get_status"),
            ):
                server.config.enable_http = server.config.enable_ws = False
                await server.start()
                self.addAsyncCleanup(server.stop)
                with patch.object(server.adapter, "call_action", side_effect=restart) as call:
                    await server.broadcast_event({"message_type": "group", "group_id": 1, "message_id": 2})
                    assert [item.args[0] for item in call.await_args_list] == [first]

    async def test_stop_in_callback_sends_offline_webhook_once(self) -> None:
        states = []
        headers = []

        async def webhook(request):
            event = await request.json()
            if event["detail_type"] == "status_update":
                headers.append((request.headers.get("X-OneBot-Version"), request.headers.get("X-Impl")))
                states.append(event["status"]["bots"][0]["online"])
            return web.Response(status=204)

        @self.bot.on_message
        async def stop(message, ctx):
            await self.bot.stop()

        async with self._v12_webhook(webhook):
            self.bot.ws.transport.recv.side_effect = [
                json.dumps({"event": 1, "body": "{}"}),
                json.dumps({"event": 9, "body": {"data": {"messageId": "m", "person": "peer", "text": "stop"}}}),
            ]
            await asyncio.wait_for(self.bot.start(), 3)
            assert states == [True, False]
            assert headers == [("12", "oopz_sdk")] * 2
            events = await self.v12.get_latest_events({})
            assert sum(e["detail_type"] == "status_update" for e in events) == 2

    async def test_stop_in_ready_does_not_dispatch_first_message_after_shutdown(self) -> None:
        self.bot.config.warmup_self_identity = False
        self.bot.ws.transport = AsyncMock(closed=False)
        self.bot.ws.transport.recv.return_value = json.dumps({
            "event": 9, "body": {"data": {"messageId": "m", "person": "peer", "text": "test"}},
        })
        message = AsyncMock()
        self.bot.on_message(message)

        @self.bot.on_ready
        async def stop(ctx):
            await self.bot.stop()

        await asyncio.wait_for(self.bot.start(), 2)
        message.assert_not_awaited()

    async def test_stop_in_open_skips_heartbeat(self) -> None:
        ws = self.bot.ws
        ws.transport = AsyncMock(closed=False)
        ws.on_open = ws.stop
        ws._heartbeat_loop = AsyncMock()
        await asyncio.wait_for(ws.start(), 2)
        ws._heartbeat_loop.assert_not_called()
        ws.transport.recv.assert_not_awaited()

    async def test_stop_in_reconnect_does_not_connect_again(self) -> None:
        self.bot.config.warmup_self_identity = False
        self.bot.config.heartbeat.reconnect_interval = 0
        self.bot.ws.transport = AsyncMock(closed=False)
        self.bot.ws.transport.recv.side_effect = [OSError("lost connection"), asyncio.CancelledError()]

        @self.bot.on_reconnect
        async def stop(ctx):
            await self.bot.stop()

        await asyncio.wait_for(self.bot.start(), 2)
        self.bot.ws.transport.connect.assert_awaited_once()

    async def test_stop_during_warmup_does_not_open_gateway(self) -> None:
        waiting, resume = asyncio.Event(), asyncio.Event()

        async def warmup(*, force):
            waiting.set()
            await resume.wait()

        server = AsyncMock()
        self.bot.add_adapter_server(server)
        self.bot.person.get_self_detail = warmup
        self.bot.ws.start = AsyncMock()
        task = asyncio.create_task(self.bot.start())
        await asyncio.wait_for(waiting.wait(), 2)
        await self.bot.stop()
        resume.set()
        await task
        server.start.assert_not_awaited()
        self.bot.ws.start.assert_not_awaited()

    async def test_stop_interrupts_profile_request_but_task_cancel_propagates(self) -> None:
        waiting = asyncio.Event()

        async def warmup(*, force):
            waiting.set()
            await pending

        self.bot.person.get_self_detail = warmup
        self.bot.ws.start = AsyncMock()
        self.bot.rest.start = AsyncMock()
        pending = asyncio.get_running_loop().create_future()
        self.bot.rest.close = AsyncMock(side_effect=lambda: pending.cancel())
        task = asyncio.create_task(self.bot.start())
        await asyncio.wait_for(waiting.wait(), 2)
        await self.bot.stop()
        await task

        waiting.clear()
        pending = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self.bot.start())
        await asyncio.wait_for(waiting.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.bot.ws.start.assert_not_awaited()

    async def test_cancel_during_error_handler_does_not_report_reconnect(self) -> None:
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.side_effect = ConnectionError("disconnected")
        reporting = asyncio.Event()

        @bot.on_error
        async def report(ctx, error):
            reporting.set()
            await asyncio.Event().wait()

        closed = AsyncMock()
        bot.on_close(closed)
        running = asyncio.create_task(bot.run())
        await asyncio.wait_for(reporting.wait(), 2)
        running.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await running
        assert closed.await_args.args[1]["reconnecting"] is False
        bot.ws.transport.connect.assert_awaited_once()

    async def test_offline_handler_can_stop_gateway_reconnect(self) -> None:
        bot = self.bot
        bot.config.warmup_self_identity = False
        bot.ws.transport = AsyncMock(closed=False)
        bot.ws.transport.recv.side_effect = [json.dumps({"event": 1}), ConnectionError("disconnected")]
        bot.on("offline")(lambda ctx, event: bot.ws.stop())
        closed = AsyncMock()
        bot.on_close(closed)
        try:
            await asyncio.wait_for(bot.run(), 2)
            bot.ws.transport.connect.assert_awaited_once()
            assert closed.await_args.args[1]["reconnecting"] is False
        finally:
            await bot.stop()

    async def test_v12_offline_auth_error_preserves_status_and_close_callbacks(self) -> None:
        for order in ("before", "after"):
            for source in ("gateway", "disconnect", "stop"):
                with self.subTest(order=order, source=source):
                    await self._offline_auth_error(order, source)

    async def _offline_auth_error(self, order: str, source: str) -> None:
        bot = OopzBot(replace(self.bot.config))
        bot.config.warmup_self_identity = False
        adapter = OneBotV12Adapter(bot, "me", db_path=self.root / "offline.db")
        server = OneBotV12Server(adapter, OneBotV12ServerConfig(port=0))
        bot.add_adapter(adapter, server=server)
        bot.ws.transport = AsyncMock(closed=False)
        waiting, release = asyncio.Event(), asyncio.Event()
        error = OopzAuthError("offline receiver", status_code=401)
        lost = ConnectionError("disconnected")
        errors, closes = [], []
        bot.on_error(lambda ctx, exc: errors.append(exc))
        bot.on_close(lambda ctx, event: closes.append(event["reconnecting"]))

        async def receive():
            if not bot.is_ready():
                return json.dumps({"event": 1})
            waiting.set()
            await release.wait()
            if source == "disconnect":
                raise lost
            return "{}"

        async def sink(event):
            if event["detail_type"] == "status_update" and not event["status"]["good"]:
                raise error

        async def disconnect():
            if source == "disconnect":
                release.set()
            elif source == "gateway":
                await bot.ws.stop()
            else:
                await bot.stop()

        bot.ws.transport.recv.side_effect = receive
        bot.ws.transport.close.side_effect = release.set
        if order == "before":
            adapter.add_event_sink(sink)
        running = asyncio.create_task(bot.run())
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            if order == "after":
                adapter.add_event_sink(sink)
            url = f"http://127.0.0.1:{server.runner.addresses[0][1]}/onebot/v12"
            async with ClientSession() as client, client.ws_connect(url) as ws:
                assert (await ws.receive_json(timeout=2))["detail_type"] == "connect"
                assert (await ws.receive_json(timeout=2))["status"]["good"]
                stopping = asyncio.create_task(disconnect())
                offline = await ws.receive_json(timeout=2)
                assert offline["detail_type"] == "status_update" and not offline["status"]["good"]
                assert (await ws.receive(timeout=2)).type == WSMsgType.CLOSE
            stopped, result = await asyncio.wait_for(
                asyncio.gather(stopping, running, return_exceptions=True), 3,
            )
            assert stopped is (error if source == "stop" else None)
            assert result is error
            assert errors == ([lost, error] if source == "disconnect" else [error])
            assert closes == [False]
            bot.ws.transport.connect.assert_awaited_once()
            assert not bot.is_stopping() and server.runner is None
        finally:
            await bot.stop()
            await asyncio.gather(running, return_exceptions=True)

    async def test_v12_offline_auth_error_rejects_webhook_action_and_reports_once(self) -> None:
        error = OopzAuthError("offline receiver", status_code=401)
        errors, states = [], []

        def sink(event):
            if event["detail_type"] == "status_update" and not event["status"]["good"]:
                raise error

        async def webhook(request):
            event = await request.json()
            if event["detail_type"] == "status_update" and not event["status"]["good"]:
                states.append(self.bot.is_stopping())
                return web.json_response([{"action": "get_self_info", "params": {}}])
            return web.Response(status=204)

        self.v12.add_event_sink(sink)
        self.bot.on_error(lambda ctx, exc: errors.append(exc))
        async with self._v12_webhook(webhook) as bot:
            bot.person.get_self_detail = AsyncMock()
            bot.ws.transport.recv.side_effect = [json.dumps({"event": 1})]
            bot.on_ready(lambda ctx: bot.ws.stop())
            with self.assertRaises(OopzAuthError) as raised:
                await asyncio.wait_for(bot.run(), 3)
            assert raised.exception is error
            assert errors == [error] and states == [True]
            bot.person.get_self_detail.assert_not_awaited()

    async def test_offline_auth_error_inside_message_stop_is_reported_once(self) -> None:
        error = OopzAuthError("offline receiver")
        errors = []
        self.bot.config.warmup_self_identity = False
        self.bot.ws.transport = AsyncMock(closed=False)
        self.bot.ws.transport.recv.side_effect = [json.dumps({
            "event": 9, "body": {"data": {"area": "a", "channel": "c", "messageId": "m", "person": "peer"}},
        })]

        def sink(event):
            if event["detail_type"] == "status_update" and not event["status"]["good"]:
                raise error

        self.v12.add_event_sink(sink)
        self.bot.on_message(lambda message, ctx: self.bot.stop())
        self.bot.on_error(lambda ctx, exc: errors.append(exc))
        with self.assertRaises(OopzAuthError) as raised:
            await asyncio.wait_for(self.bot.run(), 2)
        assert raised.exception is error
        assert errors == [error]

    async def test_gateway_only_stop_allows_slow_offline_webhook_action(self) -> None:
        async def webhook(request):
            if (await request.json())["status"]["good"]:
                return web.Response(status=204)
            await asyncio.sleep(2.1)
            return web.json_response([{"action": "get_version", "params": {}}])

        async with self._v12_webhook(webhook):
            self.bot.ws.transport.recv.return_value = json.dumps({"event": 1, "body": {}})
            self.bot.on_ready(lambda ctx: self.bot.ws.stop())
            try:
                with patch.object(self.v12, "call_action", wraps=self.v12.call_action) as call:
                    await asyncio.wait_for(self.bot.run(), 5)
                    call.assert_awaited_once_with("get_version", {}, echo=None)
            finally:
                await self.bot.stop()

    async def test_fatal_message_auth_error_marks_stopping_before_offline_webhook(self) -> None:
        offline, release = asyncio.Event(), asyncio.Event()
        error = OopzAuthError("expired")

        async def webhook(request):
            event = await request.json()
            if event["detail_type"] == "status_update" and not event["status"]["good"]:
                offline.set()
                await release.wait()
            return web.Response(status=204)

        async with self._v12_webhook(webhook) as bot:
            bot.ws.transport.recv.return_value = json.dumps({
                "event": 9, "body": {"data": {"area": "a", "channel": "c", "messageId": "m", "person": "peer"}},
            })
            bot.on_message(AsyncMock(side_effect=error))
            bot.voice.backend = AsyncMock()
            running = asyncio.create_task(bot.run())
            try:
                await asyncio.wait_for(offline.wait(), 2)
                assert bot.is_stopping()
                assert (await self.v12.call_action("get_version"))["status"] == "failed"
                with self.assertRaises(OopzAuthError) as caught:
                    await asyncio.wait_for(running, 4)
                assert caught.exception is error
                bot.voice.backend.close.assert_awaited_once()
                assert not bot.is_stopping()
            finally:
                release.set()
                await asyncio.gather(running, return_exceptions=True)

    async def test_slow_offline_webhook_does_not_hold_voice_open(self) -> None:
        ready, stopped, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        states = []

        async def webhook(request):
            online = (await request.json())["status"]["good"]
            states.append(online)
            if not online:
                await release.wait()
            return web.Response(status=204)

        async def gateway():
            await self.bot._handle_ws_message(json.dumps({"event": 1, "body": "{}"}))
            ready.set()
            await stopped.wait()

        async with self._v12_webhook(webhook):
            self.bot.ws.start = gateway
            self.bot.ws.stop = AsyncMock(side_effect=stopped.set)
            self.bot.voice.backend = AsyncMock()
            task = asyncio.create_task(self.bot.start())
            try:
                await asyncio.wait_for(ready.wait(), 2)
                await asyncio.wait_for(self.bot.stop(), 4)
                await task
                self.bot.voice.backend.close.assert_awaited_once()
                assert states == [True, False]
            finally:
                release.set()

    async def test_heartbeat_during_offline_webhook_cannot_trigger_ready(self) -> None:
        states = []
        ready, stopped = asyncio.Event(), asyncio.Event()

        async def webhook(request):
            event = await request.json()
            online = event["status"]["good"]
            states.append(online)
            if not online:
                await self.bot._handle_ws_message(json.dumps({"event": 254, "body": "{}"}))
            return web.Response()

        @self.bot.on_ready
        async def on_ready(ctx):
            ready.set()

        async with self._v12_webhook(webhook):

            async def gateway():
                await self.bot._handle_ws_message(json.dumps({"event": 1, "body": "{}"}))
                await stopped.wait()

            self.bot.ws.start = gateway
            self.bot.ws.stop = AsyncMock(side_effect=stopped.set)
            task = asyncio.create_task(self.bot.start())
            await asyncio.wait_for(ready.wait(), 2)
            await self.bot.stop()
            await task
            assert states == [True, False]
            assert not self.bot.is_ready()

    async def test_rollback_skips_unstarted_servers(self) -> None:
        self.bot._warmup_self_identity_cache = AsyncMock()
        first, busy, last = AsyncMock(), AsyncMock(), AsyncMock()
        busy.start.side_effect = OSError("port in use")
        for server in (first, busy, last):
            self.bot.add_adapter_server(server)
        with self.assertRaises(OSError):
            await self.bot.start()
        await self.bot.stop()
        first.stop.assert_awaited_once()
        last.start.assert_not_awaited()
        last.stop.assert_not_awaited()

    async def test_bind_failure_releases_resources_and_can_retry(self) -> None:
        for server in (OneBotV11Server(self.v11), OneBotV12Server(self.v12)):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                sock.listen()
                server.config.port = sock.getsockname()[1]
                with self.assertRaises(OSError):
                    await server.start()
                assert server._session is None and server.runner is None
                assert not server.adapter._event_sinks
            try:
                await server.start()
                assert server.runner.addresses == [("127.0.0.1", server.config.port)]
                assert server.adapter._event_sinks == [server.broadcast_event]
            finally:
                await server.stop()
