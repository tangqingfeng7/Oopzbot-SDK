import asyncio

from oopz_sdk import OopzBot, OopzConfig
from oopz_sdk.events import EventContext
from oopz_sdk.models import Message


async def main() -> None:
    bot = OopzBot(await OopzConfig.from_env_async())

    @bot.on_message
    async def handle_message(message: Message, ctx: EventContext):
        if message.text.strip() == "ping":
            await bot.messages.send_message("Hello from OopzBot!", area=message.area, channel=message.channel)

    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
