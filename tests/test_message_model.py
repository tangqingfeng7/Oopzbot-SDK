"""对 Message 模型解析行为的单元测试。

"""

from __future__ import annotations

import logging
from oopz_sdk import setup_logging

from oopz_sdk.models import ImageAttachment, Message, MessageSendResult, PrivateSession
from oopz_sdk.models.event import MessageDeleteEvent, VoiceChannelPresenceEvent
from oopz_sdk.models.message import MentionInfo

setup_logging("DEBUG")

def _base_payload() -> dict:
    return {
        "type": "text",
        "messageId": "m-1",
        "clientMessageId": "c-1",
        "timestamp": "1700000000000",
        "person": "u-1",
        "area": "a-1",
        "channel": "ch-1",
        "content": "hello",
        "text": "hello",
        "attachments": [],
    }


def test_message_skips_unknown_attachment_type(caplog) -> None:
    logging.getLogger("oopz_sdk").propagate = True
    logging.getLogger("oopz_sdk.models.message").propagate = True
    payload = _base_payload()
    payload["attachments"] = [
        {
            "attachmentType": "IMAGE",
            "fileKey": "k1",
            "url": "https://example.com/a.png",
            "width": 10,
            "height": 20,
        },
        {
            "attachmentType": "STICKER",
            "fileKey": "k2",
            "url": "https://example.com/b.bin",
        },
    ]

    with caplog.at_level(logging.WARNING, logger="oopz_sdk.models.message"):
        msg = Message.from_api(payload)

    assert len(msg.attachments) == 1
    only = msg.attachments[0]
    assert isinstance(only, ImageAttachment)
    assert only.file_key == "k1"
    assert only.width == 10 and only.height == 20

    assert any("STICKER" in record.getMessage() for record in caplog.records), (
        "未记录到跳过未知附件类型的 WARNING 日志"
    )


def test_message_parses_known_attachments() -> None:
    payload = _base_payload()
    payload["attachments"] = [
        {
            "attachmentType": "IMAGE",
            "fileKey": "k1",
            "url": "https://example.com/a.png",
        }
    ]

    msg = Message.from_api(payload)

    assert msg.message_id == "m-1"
    assert msg.sender_id == "u-1"
    assert msg.area == "a-1"
    assert msg.channel == "ch-1"
    assert len(msg.attachments) == 1
    assert isinstance(msg.attachments[0], ImageAttachment)


def test_message_ignores_non_mapping_attachments() -> None:
    payload = _base_payload()
    payload["attachments"] = [None, 123, "oops"]

    msg = Message.from_api(payload)

    assert msg.attachments == []


def test_session_preview_keeps_python_fields_and_typed_attachments() -> None:
    image = ImageAttachment(attachment_type="IMAGE", file_key="/im/a", file_size=1024, url="https://example.test/a")
    message = Message(
        message_id="m", sender_id="peer", reference_message_id="ref", message_type="TEXT",
        attachments=[image], mention_list=[MentionInfo(person="peer", is_bot=True)],
    )
    session = PrivateSession(session_id="s", last_time="42", message=message)
    for preview in (session, PrivateSession.model_validate(session.model_dump())):
        assert (preview.session_id, preview.last_time) == ("s", "42")
        assert (preview.message.message_id, preview.message.sender_id) == ("m", "peer")
        assert preview.message.reference_message_id == "ref"
        assert preview.message.mention_list[0].is_bot
        assert preview.message.attachments == [image]
    assert image.file_key == "/im/a" and image.file_size == 1024
    numeric = PrivateSession.from_api({"sessionId": 123, "lastTime": 0, "uid": 456, "mute": "false"})
    assert (numeric.session_id, numeric.last_time, numeric.uid, numeric.mute) == ("123", "0", "456", False)
    assert MessageSendResult.from_api({"messageId": 123, "timestamp": None}).timestamp == ""


def test_recall_and_move_keep_python_field_names() -> None:
    recall = MessageDeleteEvent(event_name="recall", event_type=8, message_id="m")
    assert recall.message_id == "m"
    move = VoiceChannelPresenceEvent(
        event_name="voice.enter", event_type=20, from_area="a", from_channel="c", active_num=2,
    )
    assert (move.from_area, move.from_channel, move.active_num) == ("a", "c", 2)
