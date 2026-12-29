"""Резервная копия базы в Telegram руководителю: каждую ночь и по команде /backup.
Восстановление: распаковать .gz → положить как data/solar.db → docker compose restart."""
import asyncio
import datetime
import gzip
import logging
import os
import shutil
import sqlite3
import tempfile

from aiogram.types import FSInputFile

import db

log = logging.getLogger("backup")
BACKUP_HOUR = int(os.getenv("BACKUP_HOUR", "3"))  # час по Ташкенту


def make_file():
    """Согласованная копия SQLite (даже во время записи) → сжатый .db.gz."""
    stamp = datetime.datetime.now(db.TZ).strftime("%Y-%m-%d_%H-%M")
    tmpdir = tempfile.mkdtemp(prefix="solar-backup-")
    raw = os.path.join(tmpdir, "solar.db")
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(raw)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    gz = os.path.join(tmpdir, f"solar-{stamp}.db.gz")
    with open(raw, "rb") as fi, gzip.open(gz, "wb") as fo:
        shutil.copyfileobj(fi, fo)
    os.remove(raw)
    return gz, tmpdir


async def send(bot, admin_ids):
    gz, tmpdir = await asyncio.to_thread(make_file)
    try:
        objs = db.list_objects()
        active = sum(1 for o in objs if o["status"] != "closed")
        caption = (f"💾 Копия базы Solar · {datetime.datetime.now(db.TZ):%d.%m.%Y %H:%M}\n"
                   f"Объектов: {len(objs)} (в работе {active})\n"
                   "Сохраните файл — по нему всё восстанавливается.")
        for aid in admin_ids:
            try:
                await bot.send_document(aid, FSInputFile(gz), caption=caption, disable_notification=True)
            except Exception as e:
                log.warning("backup to %s failed: %s", aid, e)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def loop(bot, admin_ids):
    while True:
        now = datetime.datetime.now(db.TZ)
        nxt = now.replace(hour=BACKUP_HOUR, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += datetime.timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            await send(bot, admin_ids)
        except Exception as e:
            log.warning("nightly backup failed: %s", e)
