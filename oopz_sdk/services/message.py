from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional, cast

from pydantic import ValidationError

from oopz_sdk import models
from oopz_sdk.exceptions import OopzApiError
from oopz_sdk.models.segment import Image, Mention, MentionAll, Segment
from oopz_sdk.models.message import MentionInfo
from oopz_sdk.services import BaseService, _require_int, _require_non_empty_str
from oopz_sdk.utils.image import get_image_info_from_bytes, guess_image_ext_from_bytes, read_image_bytes
from oopz_sdk.models import build_segments, normalize_message_parts
from oopz_sdk.utils.reaction_emoji import normalize_reaction_emoji


def _response_rows(value: Any, name: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise OopzApiError(f"expected a list in {name}", payload=value)
    return value


def _collect_mentions(
        parts: tuple[str | Segment, ...],
        mention_list: list[MentionInfo] | None,
        is_mention_all: bool,
) -> tuple[list[MentionInfo], bool]:
    """把 Mention / MentionAll 片段补进 mentionList 和 isMentionAll。"""
    mentions = list(mention_list or [])
    known = set()
    for item in mentions:
        if not isinstance(item, MentionInfo):
            raise TypeError(f"mention_list must contain MentionInfo models, got {type(item).__name__}")
        known.add(item.person)
    for part in parts:
        if isinstance(part, MentionAll):
            is_mention_all = True
        elif isinstance(part, Mention) and part.person not in known:
            known.add(part.person)
            mentions.append(MentionInfo(person=part.person))
    return mentions, is_mention_all


class Message(BaseService):
    async def _prepare_message_content(
            self,
            *parts: str | Segment,
            attachments: Optional[list] = None,
    ) -> tuple[str, list]:
        """
        统一处理文本 / Segment / 附件输入，输出最终 text 和 attachments。
        """
        if any(not isinstance(part, str) for part in parts):
            if attachments:
                raise ValueError("Manual attachments cannot be used together with Segment-style message parts")
            segments = await self._resolve_segments(normalize_message_parts(parts))
            return build_segments(segments)

        manual_attachments = []
        for attachment in attachments or []:
            if not isinstance(attachment, models.Attachment):
                raise TypeError("attachments must contain Attachment models")
            manual_attachments.append(attachment.to_payload())
        return "".join(cast(tuple[str, ...], parts)), manual_attachments

    def _build_message_payload(
            self,
            *,
            text: str,
            area: str,
            channel: str,
            target: str,
            mention_list: list[MentionInfo],
            attachments: list,
            is_mention_all: bool = False,
            style_tags: Optional[list] = None,
            reference_message_id: Optional[str] = None,
            animated: bool = False,
            display_name: str = "",
            duration: int = 0,
            version: str = "v2",
    ) -> dict[str, Any]:
        message_payload: dict[str, Any] = {
            "area": area,
            "channel": channel,
            "target": target,
            "text": text,
            "content": text,
            "clientMessageId": self.signer.client_message_id(),
            "timestamp": self.signer.timestamp_us(),
            "isMentionAll": is_mention_all,
            "mentionList": [mention.to_payload() for mention in mention_list],
            "styleTags": style_tags or [],
            "referenceMessageId": reference_message_id,
            "animated": animated,
            "displayName": display_name,
            "duration": duration,
            "attachments": attachments,
        }

        if version == "v2":
            return {"message": message_payload}
        if version == "v1":
            return message_payload
        raise ValueError(f"Unsupported message body version: {version}")

    async def open_private_session(self, target: str) -> models.PrivateSession:
        """打开或创建与指定用户的私信会话。"""
        target = _require_non_empty_str(target, "target")
        resp = await self._request_data("PATCH", "/client/v1/chat/v1/to", params={"target": target})
        session = self._parse_session(resp)
        if not session.session_id:
            raise OopzApiError(f"Failed to open private session for target={target}", payload=resp)
        return session

    def _parse_session(self, data: dict) -> models.PrivateSession:
        session = models.PrivateSession.from_api(data)
        if session.message is not None:
            session.message.channel = session.message.channel or session.session_id
            self._bot.media.remember_images(session.message)
        return session

    async def send_message(
            self,
            *texts: str | Segment,
            area: str,
            channel: str,
            attachments: Optional[list] = None,
            mention_list: list[MentionInfo] | None = None,
            is_mention_all: bool = False,
            style_tags: Optional[list] = None,
            reference_message_id: Optional[str] = None,
            animated: bool = False,
            display_name: str = "",
            duration: int = 0,
            version: str = "v2",
    ) -> models.MessageSendResult:
        """
        频道消息发送。
        """
        if area.strip() == "":
            raise ValueError("area is required for send_message()")
        if channel.strip() == "":
            raise ValueError("channel is required for send_message()")

        mention_list, is_mention_all = _collect_mentions(texts, mention_list, is_mention_all)
        built_text, built_attachments = await self._prepare_message_content(
            *texts,
            attachments=attachments,
        )

        default_style = ["IMPORTANT"] if self._config.use_announcement_style else []
        final_style_tags = style_tags if style_tags is not None else default_style

        body = self._build_message_payload(
            text=built_text,
            area=area,
            channel=channel,
            target="",
            attachments=built_attachments,
            mention_list=mention_list,
            is_mention_all=is_mention_all,
            style_tags=final_style_tags,
            reference_message_id=reference_message_id,
            animated=animated,
            display_name=display_name,
            duration=duration,
            version=version
        )

        url_path = "/im/session/v2/sendGimMessage" if version == "v2" else "/im/session/v1/sendGimMessage"

        resp = await self._request_data("POST", url_path, body=body)

        return models.MessageSendResult.from_api(resp)

    async def send_private_message(
            self,
            *texts: str | Segment,
            target: str,
            channel: Optional[str] = None,
            attachments: Optional[list] = None,
            mention_list: list[MentionInfo] | None = None,
            is_mention_all: bool = False,
            style_tags: Optional[list] = None,
            reference_message_id: Optional[str] = None,
            animated: bool = False,
            display_name: str = "",
            duration: int = 0,
            version: str = "v2",
    ) -> models.MessageSendResult:
        """
        私信发送：
        - 负责打开/创建私信会话
        - 然后发送到 /im/session/v2/sendImMessage
        """
        target = target.strip()
        if not target:
            raise ValueError("target is required for send_private_message()")

        mention_list, is_mention_all = _collect_mentions(texts, mention_list, is_mention_all)
        if not channel:
            session = await self.open_private_session(target)
            channel = session.session_id
        built_text, built_attachments = await self._prepare_message_content(
            *texts,
            attachments=attachments,
        )
        body = self._build_message_payload(
            area="",
            text=built_text,
            channel=channel,
            target=target,
            attachments=built_attachments,
            mention_list=mention_list,
            is_mention_all=is_mention_all,
            style_tags=style_tags,
            reference_message_id=reference_message_id,
            animated=animated,
            display_name=display_name,
            duration=duration,
            version=version,
        )

        url_path = "/im/session/v2/sendImMessage" if version == "v2" else "/im/session/v1/sendImMessage"

        resp = await self._request_data("POST", url_path, body=body)

        return models.MessageSendResult.from_api(resp)

    async def _resolve_segments(self, segments: list[Segment]) -> list[Segment]:
        resolved: list[Segment] = []

        for seg in segments:
            if isinstance(seg, Image):
                seg = await self._bot.media.resolve_image(seg)
                if seg.has_file:
                    seg = await self._upload_image_segment(seg)
            resolved.append(seg)
        return resolved

    async def recall_message(
            self,
            message_id: str,
            area: str,
            channel: str,
            timestamp: Optional[str] = None,
            target: str = "",
    ) -> models.OperationResult:
        if message_id.strip() == "":
            raise ValueError("message_id is required for recall_message")
        if area.strip() == "":
            raise ValueError("area is required for recall_message")
        if channel.strip() == "":
            raise ValueError("channel is required for recall_message")
        timestamp = timestamp or self.signer.timestamp_us()

        url_path = "/im/session/v1/recallGim"
        body = {
            "area": area,
            "channel": channel,
            "messageId": message_id,
            "timestamp": timestamp,
            "target": target,
        }
        resp = await self._request_data("POST", url_path, body=body)
        return models.OperationResult.from_api(resp)

    async def recall_private_message(
            self,
            message_id: str,
            channel: str,
            target: str,
            area: Optional[str] = None,
            timestamp: Optional[str] = None,
    ) -> models.OperationResult:
        if message_id.strip() == "":
            raise ValueError("message_id is required for recall_private_message")
        if target.strip() == "":
            raise ValueError("target is required for recall_private_message")
        if channel.strip() == "":
            channel = (await self.open_private_session(target)).session_id
        timestamp = timestamp or self.signer.timestamp_us()
        url_path = "/im/session/v1/recallIm"
        body = {
            "area": area,
            "channel": channel,
            "messageId": message_id,
            "timestamp": timestamp,
            "target": target,
        }
        resp = await self._request_data("POST", url_path, body=body)
        return models.OperationResult.from_api(resp)

    async def list_sessions(self, last_time: str = "0") -> list[models.PrivateSession]:
        """列出最近的私信会话、未读数和会话预览。"""
        data = await self._request_data(
            "POST", "/im/session/v1/sessions", body={"lastTime": str(last_time or "0")},
        )
        if not isinstance(data, dict) or "sessions" not in data:
            raise OopzApiError("expected a sessions response", payload=data)
        return [self._parse_session(row) for row in _response_rows(data["sessions"], "sessions")]

    async def get_channel_messages(
            self,
            area: str,
            channel: str,
            size: int = 50,
            *,
            before_message_id: str = "",
    ) -> list[models.Message]:
        """从新到旧读取频道消息，指定起点时不包含该条消息。"""
        area = _require_non_empty_str(area, "area")
        return await self._messages_before(area, channel, size, before_message_id)

    async def get_private_messages(
            self,
            channel: str,
            size: int = 50,
            *,
            before_message_id: str = "",
    ) -> list[models.Message]:
        """按私信会话 ID 读取消息。"""
        return await self._messages_before("", channel, size, before_message_id)

    async def _messages_before(
            self, area: str, channel: str, size: int, before_message_id: str,
    ) -> list[models.Message]:
        channel = _require_non_empty_str(channel, "channel")
        _require_int(size, "size", min_value=1)
        params = {"area": area, "channel": channel, "size": str(size)}
        if before_message_id != "":
            params["messageId"] = _require_non_empty_str(before_message_id, "before_message_id")
        data = await self._request_data("GET", "/im/session/v2/messageBefore", params=params)
        return self._parse_messages(data, area=area, channel=channel)

    async def get_top_messages(self, area: str, channel: str) -> list[models.Message]:
        """读取频道置顶消息。"""
        params = {
            "area": _require_non_empty_str(area, "area"),
            "channel": _require_non_empty_str(channel, "channel"),
        }
        data = await self._request_data("GET", "/im/session/v2/topMessages", params=params)
        return self._parse_messages(data, area=params["area"], channel=params["channel"])

    def _parse_messages(self, data: Any, *, area: str, channel: str) -> list[models.Message]:
        if not isinstance(data, dict) or "messages" not in data:
            raise OopzApiError("expected a messages list", payload=data)

        # 历史接口把引用原文单列在 referenceMessages 中，按 ID 关联到回复。
        references = {}
        for item in _response_rows(data.get("referenceMessages"), "referenceMessages"):
            if not isinstance(item, dict):
                raise OopzApiError("expected an object in referenceMessages", payload=item)
            if item.get("messageId"):
                references[str(item["messageId"])] = item
        messages = [models.Message.from_api(item) for item in _response_rows(data["messages"], "messages")]
        for message in messages:
            # 历史接口可能只返回频道 ID，沿用本次查询的会话上下文。
            message.area = message.area or area
            message.channel = message.channel or channel
            if message.reference_message_id and message.reference_message is None:
                message.reference_message = references.get(message.reference_message_id)
            self._bot.media.remember_images(message)
        return messages

    async def get_areas_unread(self, areas: list[str]) -> dict[str, list[models.ChannelUnread]]:
        """按域查询各频道的未读消息数。"""
        return await self._get_unread(areas, "/im/session/v1/areasUnread", "unReads")

    async def get_areas_mention_unread(self, areas: list[str]) -> dict[str, list[models.ChannelUnread]]:
        """按域查询各频道的未读提醒数。"""
        return await self._get_unread(areas, "/im/session/v1/areasMentionUnread", "mentionUnReads")

    async def _get_unread(
            self, areas: list[str], path: str, key: str,
    ) -> dict[str, list[models.ChannelUnread]]:
        if not isinstance(areas, (list, tuple)):
            raise TypeError("areas must be a list of area IDs")
        if not areas:
            return {}
        areas = [_require_non_empty_str(area, "area") for area in areas]
        data = await self._request_data("POST", path, body={"areas": areas})
        if not isinstance(data, dict) or key not in data:
            raise OopzApiError(f"expected {key} in unread response", payload=data)
        groups = data[key]
        if groups is None:
            return {}
        if not isinstance(groups, dict):
            raise OopzApiError(f"expected a map of areas in {key}", payload=data)
        try:
            return {
                area: [models.ChannelUnread.model_validate(item) for item in _response_rows(rows, key)]
                for area, rows in groups.items()
            }
        except ValidationError as exc:
            raise OopzApiError(f"invalid channel in {key}", payload=data) from exc

    async def get_system_message_unread_count(self) -> int:
        """查询系统消息未读总数。"""
        data = await self._request_data("GET", "/im/systemMessage/v1/unreadCount")
        if not isinstance(data, dict) or "unreadCount" not in data:
            raise OopzApiError("expected unreadCount in system message response", payload=data)
        try:
            return int(data["unreadCount"] or 0)
        except (TypeError, ValueError) as exc:
            raise OopzApiError("invalid unreadCount in system message response", payload=data) from exc

    async def _upload_image_segment(self, seg: Image) -> Image:
        def read_image():
            payload, filename = read_image_bytes(seg.file)
            width, height = seg.width, seg.height
            if width <= 0 or height <= 0:
                width, height, _ = get_image_info_from_bytes(payload)
            return payload, filename, width, height, guess_image_ext_from_bytes(payload, filename)

        payload, filename, width, height, ext = await asyncio.to_thread(read_image)

        upload_result = await self._bot.media.upload_bytes(
            payload,
            file_type="IMAGE",
            ext=ext,
            animated=seg.animated,
            display_name=seg.display_name or filename,
            image_size=(width, height),
        )

        return Image.from_uploaded(
            file_key=upload_result.file_key,
            url=upload_result.url,
            width=width,
            height=height,
            file_size=upload_result.file_size,
            animated=upload_result.animated,
            display_name=upload_result.display_name,
        )

    async def top_message(self,
                          message_id: str,
                          area: str,
                          channel: str,
                          top_message: bool = True
                          ) -> models.OperationResult:
        """置顶或取消置顶消息。"""
        if message_id.strip() == "":
            raise ValueError("message_id is required for top_message")
        if area.strip() == "":
            raise ValueError("area is required for top_message")
        if channel.strip() == "":
            raise ValueError("channel is required for top_message")
        url_path = "/im/session/v1/messageTop"

        data = await self._request_data("POST", url_path, body={
            "messageId": message_id,
            "type": "TOP" if top_message else "CANCEL_TOP",
            "area": area,
            "channel": channel
        })
        return models.OperationResult.from_api(data)

    async def _send_reaction(
            self,
            *,
            scope: Literal["channel", "private"],
            message_id: str,
            channel: str,
            emoji: str,
            reaction_type: Literal["REPLY", "WITHDRAWN"],
            area: str = "",
            target: str = "",
            anchor: str = "",
    ) -> models.OperationResult:
        """发送 reaction 操作：频道 / 私信共用。"""
        if message_id.strip() == "":
            raise ValueError("message_id is required for reaction")
        if channel.strip() == "":
            raise ValueError("channel is required for reaction")
        if emoji.strip() == "":
            raise ValueError("emoji is required for reaction")

        if scope == "channel":
            if area.strip() == "":
                raise ValueError("area is required for channel reaction")

            endpoint = "/im/session/v1/gimReaction"
            body_target = ""

        elif scope == "private":
            if target.strip() == "":
                raise ValueError("target is required for private reaction")

            endpoint = "/im/session/v1/imReaction"
            anchor = target
            body_target = target

        else:
            raise ValueError("scope must be 'channel' or 'private'")

        result = await self._request_data(
            "POST",
            endpoint,
            body={
                "anchor": anchor,
                "area": area,
                "channel": channel,
                "emoji": normalize_reaction_emoji(emoji),
                "messageId": message_id,
                "target": body_target,
                "type": reaction_type,
            },
        )
        return models.OperationResult.from_api(result)

    async def add_channel_reaction(
            self,
            message_id: str,
            area: str,
            channel: str,
            emoji: str,
            anchor: str = "",
    ) -> models.OperationResult:
        """给频道消息添加表情反应，anchor 为消息作者的 UID（网页端会传，可省略）。"""
        return await self._send_reaction(
            scope="channel",
            message_id=message_id,
            area=area,
            channel=channel,
            emoji=emoji,
            anchor=anchor,
            reaction_type="REPLY",
        )

    async def withdraw_channel_reaction(
            self,
            message_id: str,
            area: str,
            channel: str,
            emoji: str,
            anchor: str = "",
    ) -> models.OperationResult:
        """撤回频道消息表情反应，anchor 为消息作者的 UID（网页端会传，可省略）。"""
        return await self._send_reaction(
            scope="channel",
            message_id=message_id,
            area=area,
            channel=channel,
            emoji=emoji,
            anchor=anchor,
            reaction_type="WITHDRAWN",
        )

    async def add_private_reaction(
            self,
            message_id: str,
            channel: str,
            target: str,
            emoji: str,
            area: str = "",
    ) -> models.OperationResult:
        """给私信消息添加表情反应。"""
        return await self._send_reaction(
            scope="private",
            message_id=message_id,
            area=area,
            channel=channel,
            target=target,
            emoji=emoji,
            reaction_type="REPLY",
        )

    async def withdraw_private_reaction(
            self,
            message_id: str,
            channel: str,
            target: str,
            emoji: str,
            area: str = "",
    ) -> models.OperationResult:
        """撤回私信消息表情反应。"""
        return await self._send_reaction(
            scope="private",
            message_id=message_id,
            area=area,
            channel=channel,
            target=target,
            emoji=emoji,
            reaction_type="WITHDRAWN",
        )

    async def get_channel_reaction_persons(self, message_id: str, channel: str, emoji: str, page: int = 1,
                                           page_size: int = 4) -> list[str]:
        """
        获取该频道消息有哪些用户回应了这个emoji

        :param message_id: 消息 ID
        :param channel: 私信会话 ID
        :param emoji: 表情 支持真实 emoji, 十进制或者十六进制emoji字符
        :param page: 页码
        :param page_size: 每页大小
        """
        if message_id.strip() == "":
            raise ValueError("message_id is required for get_channel_reaction_persons")
        if channel.strip() == "":
            raise ValueError("channel is required for get_channel_reaction_persons")
        if emoji.strip() == "":
            raise ValueError("emoji is required for get_reaction_persons")
        data = await self._request_data("GET", "/im/session/v2/gimReactionPersons", params={
            "messageId": message_id,
            "channel": channel,
            "emoji": normalize_reaction_emoji(emoji),
            "page": page,
            "pageSize": page_size,
        })
        if not isinstance(data, list):
            raise OopzApiError(
                "response format error: expected list for get_channel_reaction_persons",
                payload=data,
            )
        return data

    async def get_private_reaction_persons(self, message_id: str, channel: str, emoji: str, page: int = 1,
                                           page_size: int = 4) -> list[str]:
        """
        获取该私信消息有哪些用户回应了这个emoji

        :param message_id: 消息 ID
        :param channel: 私信会话 ID
        :param emoji: 表情 支持代码和实际unicode字符
        :param page: 页码
        :param page_size: 每页大小
        """
        if message_id.strip() == "":
            raise ValueError("message_id is required for get_private_reaction_persons")
        if channel.strip() == "":
            raise ValueError("channel is required for get_private_reaction_persons")
        if emoji.strip() == "":
            raise ValueError("emoji is required for get_private_reaction_persons")
        data = await self._request_data("GET", "/im/session/v2/imReactionPersons", params={
            "messageId": message_id,
            "channel": channel,
            "emoji": normalize_reaction_emoji(emoji),
            "page": page,
            "pageSize": page_size,
        })
        if not isinstance(data, list):
            raise OopzApiError(
                "response format error: expected list for get_private_reaction_persons",
                payload=data,
            )
        return data

    async def get_channel_message_reactions(self, message_id: str) -> models.MessageEmojiItem:
        if message_id.strip() == "":
            raise ValueError("message_id is required for get_private_message_reactions")

        data = await self._request_data("POST", "/im/session/v1/gimReactions", body=[{"messageId": message_id}])
        if len(data) != 1:
            raise ValueError("Unexpected response format: expected list with one item for get_message_reactions")
        return models.MessageEmojiItem.from_api(data[0])

    async def get_channel_message_reactions_batch(self, message_ids: list[str]) -> list[models.MessageEmojiItem]:
        if len(message_ids) < 1:
            raise ValueError("message_ids is required for get_message_reactions")
        if not all(isinstance(mid, str) and mid.strip() for mid in message_ids):
            raise ValueError("message_ids must contain only non-empty str values")
        id_body = [{"messageId": message_id} for message_id in message_ids]
        data = await self._request_data("POST", "/im/session/v1/gimReactions", body=id_body)

        return [models.MessageEmojiItem.from_api(d) for d in data]

    async def get_private_message_reactions(self, message_id: str) -> models.MessageEmojiItem:
        if message_id.strip() == "":
            raise ValueError("message_id is required for get_private_message_reactions")

        data = await self._request_data("POST", "/im/session/v1/imReactions", body=[{"messageId": message_id}])
        if len(data) != 1:
            raise ValueError(
                "Unexpected response format: expected list with one item for get_private_message_reactions")
        return models.MessageEmojiItem.from_api(data[0])

    async def get_private_message_reactions_batch(self, message_ids: list[str]) -> list[models.MessageEmojiItem]:
        if len(message_ids) < 1:
            raise ValueError("message_ids is required for get_private_message_reactions")
        if len(message_ids) > 50:
            raise ValueError("message_ids is too large for get_private_message_reactions")
        id_body = [{"messageId": message_id} for message_id in message_ids]
        data = await self._request_data("POST", "/im/session/v1/imReactions", body=id_body)

        return [models.MessageEmojiItem.from_api(d) for d in data]


    async def send_voice_channel_interaction(self, area: str, channel: str, target: str,
                                             interaction_sticker_ids: models.VoiceInteractionSticker | str | list[
                                         models.VoiceInteractionSticker | str]) -> models.OperationResult:
        if area.strip() == "":
            raise ValueError("area is required for send_voice_channel_interaction()")
        if channel.strip() == "":
            raise ValueError("channel is required for send_voice_channel_interaction()")
        if target.strip() == "":
            raise ValueError("target is required for send_voice_channel_interaction()")

        if isinstance(interaction_sticker_ids, (str, models.VoiceInteractionSticker)):
            interaction_sticker_ids = [interaction_sticker_ids]

        if not isinstance(interaction_sticker_ids, list):
            raise TypeError(
                "interaction_sticker_ids must be a list[VoiceInteractionSticker | str], "
                "VoiceInteractionSticker, or str for send_voice_channel_interaction()"
            )

        if not all(isinstance(i, (str, models.VoiceInteractionSticker)) for i in interaction_sticker_ids):
            raise TypeError(
                "interaction_sticker_ids must contain only VoiceInteractionSticker or str values "
                "for send_voice_channel_interaction()"
            )

        sticker_ids = [
            i.value if isinstance(i, models.VoiceInteractionSticker) else i
            for i in interaction_sticker_ids
        ]

        if not sticker_ids:
            raise ValueError("interaction_sticker_ids cannot be empty for send_voice_channel_interaction()")

        result = await self._request_data(
            "POST",
            "/client/v1/interaction/v1/send",
            body={
                "area": area,
                "channel": channel,
                "interactionStickerIds": sticker_ids,
                "target": target,
            },
        )
        return models.OperationResult.from_api(result)
