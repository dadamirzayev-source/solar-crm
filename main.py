"""Запуск: uvicorn main:app --host 0.0.0.0 --port 8000
Поднимает одновременно веб-панель и Telegram-бота."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.fsm.storage.memory import MemoryStorage  # noqa: E402

import bot as botmod  # noqa: E402
import db  # noqa: E402
import rates  # noqa: E402
import backup  # noqa: E402
import web  # noqa: E402

logging.basicConfig(level=logging.INFO)
state = {"bot": None}


@asynccontextmanager
async def lifespan(app):
    db.init()
    rate_task = asyncio.create_task(rates.loop())  # курс доллара ЦБ, обновление каждые 6 часов
    task = None
    token = os.getenv("BOT_TOKEN")
    if token:
        b = Bot(token)
        dp = Dispatcher(storage=MemoryStorage())
        dp.include_router(botmod.router)
        botmod.BOT_USERNAME = (await b.get_me()).username
        await botmod.set_menu_button(b)  # общая кнопка «📱 Приложение», если задан WEBAPP_URL
        state["bot"] = b
        task = asyncio.create_task(dp.start_polling(b, handle_signals=False))
        backup_task = asyncio.create_task(backup.loop(b, botmod.ADMIN_IDS))  # копия базы каждую ночь
    else:
        logging.warning("BOT_TOKEN не задан — работает только веб-панель")
    yield
    rate_task.cancel()
    if task:
        task.cancel()
        backup_task.cancel()
        await state["bot"].session.close()


app = web.create_app(lifespan, lambda: state["bot"])
