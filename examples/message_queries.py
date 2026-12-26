import asyncio
import os

from oopz_sdk import OopzConfig, OopzRESTClient
from oopz_sdk.models import ImageAttachment


async def main() -> None:
    area = os.environ["OOPZ_AREA_ID"]
    channel = os.environ["OOPZ_CHANNEL_ID"]
    config = await OopzConfig.from_env_async()
    async with OopzRESTClient(config) as client:
        messages = client.messages
        page = await messages.get_channel_messages(area, channel, size=10)
        print("频道消息", len(page), "条，含引用原文", sum(m.reference_message is not None for m in page), "条")
        if page:
            older = await messages.get_channel_messages(
                area, channel, size=10, before_message_id=page[-1].message_id,
            )
            print("上一页", len(older), "条")
        print("置顶", len(await messages.get_top_messages(area, channel)), "条")

        sessions = await messages.list_sessions()
        print("私信会话", len(sessions), "个，未读", sum(s.unread_count for s in sessions), "条")
        preview_images = sum(
            isinstance(attachment, ImageAttachment)
            for session in sessions if session.message
            for attachment in session.message.attachments
        )
        print("会话预览中的图片", preview_images, "张")
        if sessions:
            private = await messages.get_private_messages(sessions[0].session_id, size=10)
            print("最近会话的消息", len(private), "条")

        unread = await messages.get_areas_unread([area])
        mentions = await messages.get_areas_mention_unread([area])
        print("域内未读", sum(row.count for row in unread.get(area, [])), "条")
        print("未读提及", sum(row.count for row in mentions.get(area, [])), "条")
        print("系统消息未读", await messages.get_system_message_unread_count(), "条")


if __name__ == "__main__":
    asyncio.run(main())
