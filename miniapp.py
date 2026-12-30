"""Telegram Mini App для рабочих: API + страница /app.
Вход без пароля: Telegram подписывает initData токеном бота, сервер проверяет подпись."""
import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

import bot as botmod
import db

MAX_AGE = 7 * 24 * 3600  # подпись Telegram действительна неделю


def verify_init_data(init_data: str, token: str):
    """Проверка подписи по документации Telegram. Возвращает dict пользователя или None."""
    if not init_data or not token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", None)
    if not received:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    try:
        if time.time() - int(pairs.get("auth_date", "0")) > MAX_AGE:
            return None
        return json.loads(pairs.get("user", "{}")) or None
    except (ValueError, json.JSONDecodeError):
        return None


def create_router(get_bot):
    r = APIRouter()
    page = Path(__file__).parent / "static" / "app.html"

    @r.get("/app")
    async def app_page():
        return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})

    async def who(request: Request):
        tg = verify_init_data(request.headers.get("X-Init-Data", ""), os.getenv("BOT_TOKEN", ""))
        if not tg or "id" not in tg:
            raise HTTPException(401, "bad init data")
        name = " ".join(x for x in [tg.get("first_name"), tg.get("last_name")] if x) or str(tg["id"])
        u = db.get_or_create_user(tg["id"], name, tg.get("username"))
        if not botmod.has_access(u, tg["id"]):
            raise HTTPException(403, "no access")
        return {"u": u, "tg": tg["id"], "admin": botmod.is_admin(tg["id"]), "lang": db.user_lang(tg["id"])}

    def obj_json(o, ctx):
        roles = db.user_roles_on_object(ctx["u"]["id"], o)
        d = {k: o[k] for k in ("id", "client_name", "address", "phone", "kw", "status", "shipped_qty",
                               "welding_team", "electric_team", "supply_team", "note", "lat", "lon")}
        d["roles"] = list(roles)
        d["actions"] = botmod.available_actions(o, roles, ctx["admin"])
        d["team_spent"] = db.team_spent_on_object(o["id"], list(roles.values()))
        if ctx["admin"]:  # финансы видит только руководитель
            d.update(price=o["price"], paid=o["paid"], debt=o["debt"], spent=o["spent"], currency=o["currency"])
        return d

    def my_objects(ctx):
        return (db.list_objects(active_only=True) if ctx["admin"]
                else db.objects_for_user(ctx["u"]["id"]))

    def get_obj_checked(ctx, oid):
        o = db.get_object(oid)
        if not o or not botmod.can_see_object(ctx["u"], ctx["tg"], o):
            raise HTTPException(404, "object")
        return o

    def can_edit(ctx, e):
        return bool(e) and (ctx["admin"] or (e["user_id"] == ctx["u"]["id"] and e["object_status"] != "closed"))

    def exp_json(e, ctx):
        keys = ("id", "object_id", "client_name", "amount", "category", "comment", "created_at",
                "updated_at", "user_name", "team_name")
        d = {k: e[k] for k in keys}
        d["editable"] = can_edit(ctx, e)
        return d

    @r.get("/api/app/me")
    async def me(ctx=Depends(who)):
        return {"name": ctx["u"]["name"], "lang": ctx["lang"], "admin": ctx["admin"],
                "teams": [{"name": t["name"], "kind": t["kind"]} for t in db.user_teams(ctx["u"]["id"])],
                "categories": db.CATEGORIES}

    @r.post("/api/app/admin-login")
    async def admin_login(request: Request, ctx=Depends(who)):
        """Руководитель в Telegram входит в полную панель без пароля: подпись Telegram + его ID в ADMIN_IDS."""
        if not ctx["admin"]:
            raise HTTPException(403, "admin only")
        request.session["ok"] = True
        request.session["tg"] = True  # вход через Telegram
        return {"ok": True}

    @r.post("/api/app/lang")
    async def set_lang(request: Request, ctx=Depends(who)):
        lang = (await request.json()).get("lang")
        if lang in ("ru", "uz", "uzc"):
            db.set_lang(ctx["tg"], lang)
            b = get_bot()
            if b:
                await botmod.set_menu_button(b, ctx["tg"], lang)
        return {"ok": True}

    @r.get("/api/app/objects")
    async def objects(ctx=Depends(who)):
        return [obj_json(o, ctx) for o in my_objects(ctx)[:100]]

    @r.post("/api/app/objects/{oid}/action")
    async def action(oid: int, request: Request, ctx=Depends(who)):
        body = await request.json()
        act = body.get("act")
        o = get_obj_checked(ctx, oid)
        roles = db.user_roles_on_object(ctx["u"]["id"], o)
        if act not in botmod.available_actions(o, roles, ctx["admin"]):
            raise HTTPException(409, "not available")
        reason = botmod.blocked_reason(o, act, ctx["lang"])
        if reason:
            raise HTTPException(409, reason)
        qty = 0
        if act == "ship":
            try:
                qty = int(body.get("qty") or 0)
            except (TypeError, ValueError):
                qty = 0
            if qty <= 0:
                raise HTTPException(400, "qty")
        msg = await botmod.apply_action(get_bot(), act, oid, actor=ctx["u"]["name"], lang=ctx["lang"],
                                        qty=qty, comment=(body.get("comment") or "").strip()[:300],
                                        user_id=ctx["u"]["id"])
        return {"ok": True, "message": msg, "object": obj_json(db.get_object(oid), ctx)}

    @r.get("/api/app/items")
    async def items(ctx=Depends(who)):
        if not (ctx["admin"] or botmod.is_supply(ctx["tg"])):
            return []
        return [{"id": it["id"], "name": it["name"], "unit": it["unit"], "balance": it["balance"], "low": bool(it["low"])}
                for it in db.list_items()]

    @r.post("/api/app/objects/{oid}/ship")
    async def ship_items(oid: int, request: Request, ctx=Depends(who)):
        body = await request.json()
        o = get_obj_checked(ctx, oid)
        roles = db.user_roles_on_object(ctx["u"]["id"], o)
        if "ship" not in botmod.available_actions(o, roles, ctx["admin"]):
            raise HTTPException(409, "not available")
        valid = {it["id"] for it in db.list_items()}
        lines = []
        for ln in body.get("items") or []:
            try:
                iid, qv = int(ln.get("item_id")), float(str(ln.get("qty")).replace(",", "."))
            except (TypeError, ValueError):
                continue
            if iid in valid and qv > 0:
                lines.append((iid, qv))
        if not lines:
            raise HTTPException(400, "items")
        msg = await botmod.apply_shipment(get_bot(), oid, lines, actor=ctx["u"]["name"], lang=ctx["lang"],
                                          comment=(body.get("comment") or "").strip()[:300], user_id=ctx["u"]["id"])
        return {"ok": True, "message": msg, "object": obj_json(db.get_object(oid), ctx)}

    @r.get("/api/app/expenses")
    async def expenses(ctx=Depends(who)):
        return [exp_json(e, ctx) for e in db.expenses_for_user(ctx["u"]["id"], 50)]

    def parse_expense(body):
        amount = botmod.parse_amount(str(body.get("amount", "")))
        cat = body.get("category")
        if not amount or cat not in db.CATEGORIES:
            raise HTTPException(400, "amount/category")
        return amount, cat, (body.get("comment") or "").strip()[:500]

    @r.post("/api/app/expenses")
    async def add_expense(request: Request, ctx=Depends(who)):
        body = await request.json()
        o = get_obj_checked(ctx, int(body.get("object_id") or 0))
        if o["status"] == "closed":
            raise HTTPException(409, "closed")
        amount, cat, comment = parse_expense(body)
        roles = db.user_roles_on_object(ctx["u"]["id"], o)
        team_id = None if ctx["admin"] else next(iter(roles.values()))
        eid = db.add_expense(o["id"], team_id, ctx["u"]["id"], amount, cat, comment)
        e = db.get_expense(eid)
        b = get_bot()
        if b and botmod.NOTIFY_EXPENSES and not ctx["admin"]:
            await botmod.notify_new_expense(b, ctx["u"], e)
        return exp_json(e, ctx)

    @r.post("/api/app/expenses/{eid}")
    async def edit_expense(eid: int, request: Request, ctx=Depends(who)):
        e = db.get_expense(eid)
        if not can_edit(ctx, e):
            raise HTTPException(403, "edit")
        amount, cat, comment = parse_expense(await request.json())
        db.update_expense(eid, amount=amount, category=cat, comment=comment)
        return exp_json(db.get_expense(eid), ctx)

    @r.delete("/api/app/expenses/{eid}")
    async def delete_expense(eid: int, ctx=Depends(who)):
        if not can_edit(ctx, db.get_expense(eid)):
            raise HTTPException(403, "delete")
        db.delete_expense(eid)
        return {"ok": True}

    return r
