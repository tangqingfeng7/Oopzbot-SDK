"""上传图片并通过私信发送示例。"""

import asyncio
import os

from oopz_sdk import OopzConfig, OopzRESTClient
from oopz_sdk.models.segment import Image


async def main() -> None:
    config = await OopzConfig.from_env_async()
    async with OopzRESTClient(config) as sender:
        result = await sender.messages.send_private_message(
            "这是一张通过 SDK 上传的图片\n",
            Image.from_file("demo.png"),
            target=os.environ["OOPZ_TARGET_UID"],
        )
        print(f"私信发送成功，message_id={result.message_id}")


if __name__ == "__main__":
    asyncio.run(main())
