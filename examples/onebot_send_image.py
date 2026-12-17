import argparse
import asyncio
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

import aiohttp


async def main(group_id: int, source: str) -> int:
    base = os.getenv("ONEBOT_URL", "http://127.0.0.1:6700").rstrip("/")
    token = os.getenv("ONEBOT_ACCESS_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with aiohttp.ClientSession(headers=headers, raise_for_status=True) as session:
        async with session.get(f"{base}/get_status") as response:
            status = await response.json()
        if not status["data"]["online"]:
            raise RuntimeError("Oopz 尚未连接")

        file = source if source.startswith(("http://", "https://")) else Path(source).resolve().as_uri()
        name = unquote(urlsplit(file).path.rsplit("/", 1)[-1])
        image = {"file": file, "display_name": name}
        if name.lower().endswith(".gif"):
            image["animated"] = True
        payload = {
            "group_id": group_id,
            "message": [
                {"type": "text", "data": {"text": "SDK 测试"}},
                {"type": "image", "data": image},
            ],
        }
        async with session.post(f"{base}/send_group_msg", json=payload) as response:
            result = await response.json()
        if result["status"] != "ok":
            raise RuntimeError(result["message"])
        return result["data"]["message_id"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="通过 OneBot v11 发图")
    parser.add_argument("group_id", type=int, help="get_group_list 返回的 group_id")
    parser.add_argument("source", help="本地图片路径或图片 URL")
    args = parser.parse_args()
    print(asyncio.run(main(args.group_id, args.source)))
