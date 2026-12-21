"""Fast asyncio + uvloop entry point for Flarevo Campaigns AdBot."""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from bot_api_extensions import configure_bot_settings_10_5
from config import settings
from database import Database
from handlers import router
from worker import UserbotEngine

try:
    import uvloop

    uvloop.install()
except ImportError:
    pass


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is missing. Copy .env.example to .env and set BOT_TOKEN.")

    db = Database(settings.db_path, settings.encryption_key)
    await db.init()
    for owner_id in settings.admin_ids:
        await db.ensure_user(owner_id)

    worker = UserbotEngine(db)
    session = AiohttpSession()
    bot = Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    dp["db"] = db
    dp["worker"] = worker

    me = await bot.get_me()
    await bot.set_my_commands(
        [
            BotCommand(command="start", description=f"Open {settings.bot_name} dashboard"),
            BotCommand(command="ads", description="Manage ad campaign slots"),
            BotCommand(command="accounts", description="Manage hosted accounts & branding"),
            BotCommand(command="safety", description="Account safety, rate limits & warmup"),
            BotCommand(command="premium", description="Upgrade plan & Telegram Stars"),
            BotCommand(command="admin", description="Admin panel & subscriptions (Owners)"),
            BotCommand(command="status_emoji", description="Set premium emoji status"),
        ]
    )
    await configure_bot_settings_10_5(settings.bot_token)

    logging.info("%s running as @%s (id=%s)", settings.bot_name, me.username, me.id)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        for uid in list(worker.broadcast_tasks.keys()):
            await worker.stop_broadcast(uid)
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
