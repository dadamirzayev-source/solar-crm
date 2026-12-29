"""Курс доллара (ЦБ Узбекистана) и распознавание валюты суммы.
Правило: сумма меньше 50 000 — доллары, от 50 000 — узбекские сумы.
Можно указать явно: «3000$», «$3000», «40000 сум»."""
import asyncio
import json
import logging
import os
import re
import time
import urllib.request

USD_THRESHOLD = 50_000
CBU_URL = "https://cbu.uz/ru/arkhiv-kursov-valyut/json/USD/"
_rate = {"v": float(os.getenv("USD_RATE", "12800")), "t": 0.0, "src": "default", "date": ""}
log = logging.getLogger("rates")


def get():
    """Текущий курс: сумов за 1 доллар."""
    return _rate["v"]


def info():
    return dict(_rate)


def refresh():
    try:
        with urllib.request.urlopen(CBU_URL, timeout=8) as r:
            d = json.load(r)
        d = d[0] if isinstance(d, list) else d
        v = float(str(d.get("Rate") or d.get("rate")).replace(",", "."))
        if v > 1000:
            _rate.update(v=v, t=time.time(), src="cbu", date=d.get("Date", ""))
            log.info("Курс USD (ЦБ): %s", v)
    except Exception as e:  # нет связи — остаётся последний известный курс
        log.warning("Курс ЦБ не получен: %s", e)


async def loop():
    while True:
        await asyncio.to_thread(refresh)
        await asyncio.sleep(6 * 3600)


def parse_money(text):
    """'3000' -> (3000, 'USD'); '36 000 000' -> (36000000, 'UZS'); '$3000'/'3000$' -> USD; '40000 сум' -> UZS."""
    s = str(text or "").strip().lower()
    if not s:
        return 0.0, "UZS"
    forced = None
    if "$" in s or "usd" in s or "долл" in s or "dollar" in s:
        forced = "USD"
    elif re.search(r"сум|сўм|so'?m|sum|uzs", s):
        forced = "UZS"
    digits = re.sub(r"[^\d.,]", "", s).replace(",", ".")
    if digits.count(".") > 1:  # 36.000.000 — точки как разделители тысяч
        digits = digits.replace(".", "")
    try:
        v = float(digits) if digits else 0.0
    except ValueError:
        v = 0.0
    cur = forced or ("USD" if 0 < v < USD_THRESHOLD else "UZS")
    return v, cur


def to_uzs(v, cur, rate=None):
    return (v or 0) * (rate or get()) if cur == "USD" else (v or 0)


def convert(v, src, dst, rate=None):
    if src == dst:
        return v or 0
    r = rate or get()
    return (v or 0) * r if dst == "UZS" else (v or 0) / r
