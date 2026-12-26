from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from oopz_sdk import ImageAttachment, OopzApiError, OopzRESTClient
from oopz_sdk.models.segment import Image
from oopz_sdk.testing.factories import make_config


class MessageQueriesTest(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        client = OopzRESTClient(make_config())
        self.messages = client.messages
        self.request = client.transport.request_data = AsyncMock()

    async def test_sessions_and_private_history(self) -> None:
        self.request.return_value = {"sessions": [
            {"uid": "u", "sessionId": "s", "lastTime": "123", "unReadCount": 2,
             "message": {"messageId": "m", "text": "hello"}},
        ]}
        session, = await self.messages.list_sessions()
        self.request.assert_awaited_once_with(
            "POST", "/im/session/v1/sessions", params=None, body={"lastTime": "0"},
        )
        assert session.unread_count == 2
        assert session.message.text == "hello"
        assert session.message.channel == session.session_id

        self.request.return_value = {"messages": []}
        assert await self.messages.get_private_messages(
            session.session_id, size=10, before_message_id=session.message.message_id,
        ) == []
        self.request.assert_awaited_with(
            "GET", "/im/session/v2/messageBefore", body=None,
            params={"area": "", "channel": "s", "size": "10", "messageId": "m"},
        )

    async def test_invalid_mentions_fail_before_session_or_upload(self) -> None:
        with self.assertRaisesRegex(TypeError, "MentionInfo"):
            await self.messages.send_private_message("hi", target="peer", mention_list=["peer"])
        with self.assertRaisesRegex(TypeError, "MentionInfo"):
            await self.messages.send_message(Image("missing.png"), area="a", channel="c", mention_list=["peer"])
        self.request.assert_not_awaited()

    async def test_channel_history_joins_references_by_id_and_keeps_inline_content(self) -> None:
        self.request.return_value = {
            "messages": [
                {"messageId": "4", "referenceMessageId": "2"},
                {"messageId": "3", "referenceMessageId": "1", "referenceMessage": {"text": "inline"}},
                {"messageId": "2", "referenceMessageId": "missing", "area": "origin", "channel": "other"},
            ],
            "referenceMessages": [
                {"messageId": "1", "text": "other"}, {"messageId": "2", "text": "original"},
            ],
        }
        page = await self.messages.get_channel_messages("a", "c", 3)
        assert self.request.await_args.kwargs["params"] == {"area": "a", "channel": "c", "size": "3"}
        assert page[0].reference_message["text"] == "original"
        assert (page[0].area, page[0].channel) == ("a", "c")
        assert (page[2].area, page[2].channel) == ("origin", "other")
        assert page[1].reference_message["text"] == "inline"
        assert page[2].reference_message is None
        await self.messages.get_channel_messages("a", "c", before_message_id=page[-1].message_id)
        assert self.request.await_args.kwargs["params"]["messageId"] == "2"

    async def test_top_messages(self) -> None:
        self.request.return_value = {
            "messages": [{"messageId": "reply", "referenceMessageId": "m"}],
            "referenceMessages": [{"messageId": "m", "text": "original"}],
        }
        pinned, = await self.messages.get_top_messages("a", "c")
        assert (pinned.area, pinned.channel) == ("a", "c")
        assert pinned.reference_message["text"] == "original"
        self.request.assert_awaited_once_with(
            "GET", "/im/session/v2/topMessages", params={"area": "a", "channel": "c"}, body=None,
        )

    async def test_preview_and_reference_images_can_be_reused_by_key(self) -> None:
        def picture(name):
            image = ImageAttachment.from_manually(
                file_key=f"/im/{name}", url=f"https://example.test/{name}", width=12, height=8,
            )
            return {"messageId": name, "attachments": [image.to_payload()]}

        self.request.return_value = {"sessionId": "s", "message": picture("opened")}
        await self.messages.open_private_session("peer")
        self.request.return_value = {"sessions": [{"sessionId": "s", "message": picture("preview")}]}
        await self.messages.list_sessions()
        self.request.return_value = {
            "messages": [{"messageId": "m", "referenceMessageId": "ref"}],
            "referenceMessages": [picture("ref")],
        }
        await self.messages.get_private_messages("s")
        for name in ("opened", "preview", "ref"):
            text, images = await self.messages._prepare_message_content(Image(file_key=f"/im/{name}"))
            assert text == f"![IMAGEw12h8](/im/{name})"
            assert images[0]["url"] == f"https://example.test/{name}"

    async def test_empty_history_and_pins_accept_null_lists(self) -> None:
        self.request.return_value = {"messages": None, "referenceMessages": None}
        assert await self.messages.get_channel_messages("a", "c") == []
        assert await self.messages.get_private_messages("s") == []
        assert await self.messages.get_top_messages("a", "c") == []

    async def test_unread_counts(self) -> None:
        assert await self.messages.get_areas_unread([]) == {}
        self.request.assert_not_awaited()
        self.request.return_value = {"unReads": {"a": [{"channel": "c", "messageId": "m", "count": 4}], "b": []}}
        unread = await self.messages.get_areas_unread(["a", "b"])
        self.request.assert_awaited_with(
            "POST", "/im/session/v1/areasUnread", params=None, body={"areas": ["a", "b"]},
        )
        assert unread["a"][0].count == 4 and unread["a"][0].message_id == "m"
        assert unread["b"] == []
        self.request.return_value = {"mentionUnReads": {"a": [{"channel": "c", "count": 1, "hasReadTime": "456"}]}}
        mentions = await self.messages.get_areas_mention_unread(["a"])
        assert mentions["a"][0].has_read_time == "456"
        assert self.request.await_args.args == ("POST", "/im/session/v1/areasMentionUnread")
        self.request.return_value = {"unreadCount": 0}
        assert await self.messages.get_system_message_unread_count() == 0
        assert self.request.await_args.args == ("GET", "/im/systemMessage/v1/unreadCount")
        for value in ("bad", None, False, -1, 1.5):
            self.request.return_value = {"unreadCount": value}
            with self.assertRaises(OopzApiError):
                await self.messages.get_system_message_unread_count()

    async def test_unread_requires_area_ids_and_accepts_numeric_response_fields(self) -> None:
        for invalid in ("area", "", [123]):
            with self.assertRaises(TypeError):
                await self.messages.get_areas_unread(invalid)
        with self.assertRaises(ValueError):
            await self.messages.get_areas_mention_unread([" "])
        self.request.assert_not_awaited()
        self.request.return_value = {"unReads": {"a": [
            {"channel": 12, "messageId": 345, "hasReadTime": 678, "count": 1},
        ]}}
        result = await self.messages.get_areas_unread(["a"])
        row, = result["a"]
        assert (row.channel, row.message_id, row.has_read_time) == ("12", "345", "678")

    async def test_unexpected_query_containers_raise_api_errors(self) -> None:
        for data, query, args in (
            ({"sessions": {}}, self.messages.list_sessions, ()),
            ({"messages": [], "referenceMessages": "bad"}, self.messages.get_private_messages, ("s",)),
            ({"messages": [], "referenceMessages": [None]}, self.messages.get_top_messages, ("a", "c")),
            ({"unReads": []}, self.messages.get_areas_unread, (["a"],)),
            ({"mentionUnReads": {"a": {}}}, self.messages.get_areas_mention_unread, (["a"],)),
            ({"unReads": {"a": [{"channel": "c"}]}}, self.messages.get_areas_unread, (["a"],)),
        ):
            self.request.return_value = data
            with self.assertRaises(OopzApiError):
                await query(*args)

    async def test_history_requires_a_channel_and_a_valid_page(self) -> None:
        with self.assertRaises(ValueError):
            await self.messages.get_channel_messages("", "c")
        with self.assertRaises(ValueError):
            await self.messages.get_private_messages("s", size=0)
        with self.assertRaises(ValueError):
            await self.messages.get_private_messages("s", before_message_id=" ")
        for size in (True, 1.5, "10"):
            with self.assertRaises(TypeError):
                await self.messages.get_channel_messages("a", "c", size=size)
            with self.assertRaises(TypeError):
                await self.messages.get_private_messages("s", size=size)
        self.request.assert_not_awaited()
        self.request.return_value = {}
        with self.assertRaises(OopzApiError):
            await self.messages.get_private_messages("s")
