"""接收频道提及和撤回通知。运行前安装 nonebot2[fastapi] 和 nonebot-adapter-onebot。"""

import nonebot
from nonebot.adapters.onebot.v12 import Adapter
from nonebot.adapters.onebot.v12.event import (
    ChannelMessageDeleteEvent,
    ChannelMessageEvent,
    NoticeEvent,
    PrivateMessageDeleteEvent,
)
from nonebot.rule import to_me


async def on_mention(event: ChannelMessageEvent) -> None:
    print("登录号", event.self.user_id, "消息 ID", event.message_id, "正文", event.get_plaintext())


async def on_recall(event: NoticeEvent) -> None:
    if isinstance(event, ChannelMessageDeleteEvent):
        print("频道消息撤回", event.channel_id, event.message_id)
    elif isinstance(event, PrivateMessageDeleteEvent):
        extra = getattr(event, "extra", {})
        print(
            "私信撤回", extra.get("oopz_channel_id") or "未知", event.message_id,
            "原作者 UID", extra.get("oopz_user_id") or "未知", "收件人 UID", extra.get("oopz_target_id") or "未知",
        )


if __name__ == "__main__":
    nonebot.init(driver="~fastapi", host="127.0.0.1")
    nonebot.get_driver().register_adapter(Adapter)
    nonebot.on_message(rule=to_me(), block=False).append_handler(on_mention)
    nonebot.on_notice().append_handler(on_recall)
    nonebot.run()
