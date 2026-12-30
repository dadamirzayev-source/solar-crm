"""Веб-панель руководителя (работает на ПК и в телефоне)."""
import os
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

import bot as botmod
import db
import miniapp
import rates

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")


class LoginRequired(Exception):
    pass


def auth(request: Request):
    if not request.session.get("ok"):
        raise LoginRequired()


def num(v, default=0.0):
    try:
        return float(str(v).replace(" ", "").replace(" ", "").replace(",", ".")) if str(v).strip() else default
    except ValueError:
        return default


def int_or_none(v):
    return int(v) if v and str(v).isdigit() else None


def back(url):
    return RedirectResponse(url, status_code=303)


def create_app(lifespan, get_bot):
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=500)  # сжатие страниц — быстрее по мобильному интернету
    app.add_middleware(SessionMiddleware, secret_key=os.getenv("SECRET_KEY") or secrets.token_hex(32),
                       max_age=60 * 60 * 24 * 30, https_only=os.getenv("HTTPS_ONLY") == "1")
    tpl = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
    tpl.env.filters["money"] = botmod.money
    tpl.env.filters["cm"] = lambda v, cur="UZS": botmod.cmoney(v, cur)  # сумма в валюте: $ или сум
    tpl.env.globals["rate"] = rates.info
    tpl.env.globals["UNITS"] = db.UNITS
    tpl.env.globals.update(STATUSES=db.STATUSES, KINDS=db.KINDS, CATEGORIES=db.CATEGORIES)

    def render(request, name, **ctx):
        flash = request.session.pop("flash", None)
        return tpl.TemplateResponse(request, name, {"flash": flash, **ctx})

    def flash(request, text):
        request.session["flash"] = text

    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.middleware("http")
    async def cache_static(request, call_next):  # значки и манифест кешируются в телефоне на неделю
        resp = await call_next(request)
        if request.url.path.startswith("/static/") and not request.url.path.endswith(".html"):
            resp.headers["Cache-Control"] = "public, max-age=604800"
        return resp

    @app.get("/sw.js")
    async def service_worker():
        return FileResponse(static_dir / "sw.js", media_type="application/javascript")

    @app.exception_handler(LoginRequired)
    async def _login_required(request, exc):
        return back("/login")

    @app.get("/login")
    async def login_page(request: Request):
        return render(request, "login.html")

    @app.post("/login")
    async def login(request: Request, password: str = Form(...)):
        if ADMIN_PASSWORD and secrets.compare_digest(password, ADMIN_PASSWORD):
            request.session["ok"] = True
            return back("/")
        flash(request, "Неверный пароль")
        return back("/login")

    @app.get("/logout")
    async def logout(request: Request):
        request.session.clear()
        return back("/login")

    r = APIRouter(dependencies=[Depends(auth)])

    # ---------- объекты ----------
    @r.get("/")
    async def dashboard(request: Request, status: str = "active", q: str = ""):
        if status == "active":
            objs = db.list_objects(active_only=True, search=q or None)
        elif status == "all":
            objs = db.list_objects(search=q or None)
        elif status == "debt":
            objs = [o for o in db.list_objects(search=q or None) if o["debt"] > 0]
        else:
            objs = db.list_objects(status=status, search=q or None)
        return render(request, "dashboard.html", objs=objs, t=db.totals(objs),
                      all_t=db.totals(db.list_objects()), status=status, q=q)

    def teams_by_kind():
        return {k: db.list_teams(kind=k) for k in db.KINDS}

    def parse_latlon(text):
        """«41.311, 69.279» или ссылка Google/Yandex-карт → (lat, lon)."""
        import re
        nums = re.findall(r"-?\d{1,3}\.\d{3,}", text or "")
        if len(nums) < 2:
            return None, None
        a, b = float(nums[0]), float(nums[1])
        if "yandex" in (text or "") and ("pt=" in text or "ll=" in text):
            a, b = b, a  # у Яндекса порядок: долгота, широта
        if -90 <= a <= 90 and -180 <= b <= 180:
            return round(a, 6), round(b, 6)
        return None, None

    def obj_data(form):
        price, cur = rates.parse_money(form.get("price"))
        lat, lon = parse_latlon(form.get("location", ""))
        extra = {"address": form.get("address", "").strip()} if "address" in form else {}  # поле убрано из формы
        return {**extra,
            "client_name": form.get("client_name", "").strip(),
            "phone": form.get("phone", "").strip(),
            "kw": num(form.get("kw")),
            "price": price,
            "currency": cur,
            "lat": lat,
            "lon": lon,
            "note": form.get("note", "").strip(),
            "welding_team_id": int_or_none(form.get("welding_team_id")),
            "electric_team_id": int_or_none(form.get("electric_team_id")),
            "supply_team_id": int_or_none(form.get("supply_team_id")),
        }

    @r.get("/objects/new")
    async def new_object(request: Request):
        return render(request, "object_form.html", o=None, teams=teams_by_kind())

    @r.post("/objects/new")
    async def create_object(request: Request):
        form = await request.form()
        oid = db.create_object(obj_data(form))
        prepay, pcur = rates.parse_money(form.get("prepay"))
        if prepay > 0:
            db.add_payment(oid, prepay, "Предоплата", currency=pcur)
        o = db.get_object(oid)
        b = get_bot()
        if b:  # сообщаем назначенным бригадам о новом объекте (каждому на его языке)
            await botmod.notify_new_object(b, o)
        flash(request, "Объект создан")
        return back(f"/objects/{oid}")

    @r.get("/objects/{oid}")
    async def object_page(request: Request, oid: int):
        o = db.get_object(oid)
        if not o:
            return back("/")
        exps = db.object_expenses(oid)
        by_team = {}
        for e in exps:
            key = e["team_name"] or "Руководитель"
            by_team[key] = by_team.get(key, 0) + e["amount"]
        acts = [(a, botmod.action_label("ru", a)) for a in botmod.available_actions(o, {}, True) if a != "ship"]
        return render(request, "object.html", o=o, payments=db.payments(oid), exps=exps,
                      shipments=db.shipments(oid), materials=db.object_materials(oid), stock_items=db.list_items(),
                      by_team=by_team, acts=acts, teams=teams_by_kind(),
                      all_teams=db.list_teams(active=False))

    @r.get("/objects/{oid}/edit")
    async def edit_object_page(request: Request, oid: int):
        return render(request, "object_form.html", o=db.get_object(oid), teams=teams_by_kind())

    @r.post("/objects/{oid}/edit")
    async def edit_object(request: Request, oid: int):
        form = await request.form()
        data = obj_data(form)
        new_status = form.get("status")
        if new_status in db.STATUSES:
            data["status"] = new_status
        db.update_object(oid, data)
        reset = {"welding": dict(welding_done_at=None, electric_done_at=None, closed_at=None),
                 "electric": dict(electric_done_at=None, closed_at=None),
                 "ready": dict(closed_at=None)}.get(new_status)
        if reset:  # этап вернули назад — снова показываем кнопки завершения нужным рабочим
            db.set_object(oid, **reset)
        flash(request, "Сохранено")
        return back(f"/objects/{oid}")

    @r.post("/objects/{oid}/delete")
    async def delete_object(request: Request, oid: int):
        db.delete_object(oid)
        flash(request, f"Объект #{oid} удалён")
        return back("/")

    @r.post("/objects/{oid}/action")
    async def object_action(request: Request, oid: int, act: str = Form(...)):
        o = db.get_object(oid)
        if o and act != "ship" and act in botmod.available_actions(o, {}, True):
            flash(request, await botmod.apply_action(get_bot(), act, oid))
        return back(f"/objects/{oid}")

    # ---------- отгрузки ----------
    @r.post("/objects/{oid}/shipments")
    async def add_shipment(request: Request, oid: int, qty: str = Form(...), comment: str = Form("")):
        n = int(num(qty))
        if n > 0:
            flash(request, await botmod.apply_action(get_bot(), "ship", oid, qty=n, comment=comment.strip()))
        return back(f"/objects/{oid}#shipments")

    @r.post("/shipments/{sid}/delete")
    async def delete_shipment(request: Request, sid: int):
        sh = db.delete_shipment(sid)
        return back(f"/objects/{sh['object_id']}#shipments" if sh else "/")

    # ---------- оплаты ----------
    @r.post("/objects/{oid}/payments")
    async def add_payment(request: Request, oid: int, amount: str = Form(...), note: str = Form(""),
                          paid_at: str = Form("")):
        a, cur = rates.parse_money(amount)
        if a:
            db.add_payment(oid, a, note.strip(), paid_at.replace("T", " ") or None, currency=cur)
            flash(request, f"Оплата {botmod.cmoney(a, cur)} добавлена")
        return back(f"/objects/{oid}#payments")

    @r.post("/payments/{pid}/delete")
    async def delete_payment(request: Request, pid: int):
        p = db.delete_payment(pid)
        return back(f"/objects/{p['object_id']}#payments" if p else "/")

    # ---------- расходы ----------
    @r.post("/objects/{oid}/expenses")
    async def add_expense(request: Request, oid: int, amount: str = Form(...), category: str = Form(""),
                          comment: str = Form(""), team_id: str = Form("")):
        a = num(amount)
        if a:
            db.add_expense(oid, int_or_none(team_id), None, a, category, comment.strip())
            flash(request, f"Расход {botmod.money(a)} добавлен")
        return back(f"/objects/{oid}#expenses")

    @r.post("/expenses/{eid}/edit")
    async def edit_expense(request: Request, eid: int, amount: str = Form(...), category: str = Form(""),
                           comment: str = Form(""), team_id: str = Form("")):
        e = db.get_expense(eid)
        if e:
            db.update_expense(eid, amount=num(amount, e["amount"]), category=category,
                              comment=comment.strip(), team_id=int_or_none(team_id))
            flash(request, f"Расход #{eid} изменён")
        return back(f"/objects/{e['object_id']}#expenses" if e else "/")

    @r.post("/expenses/{eid}/delete")
    async def delete_expense(request: Request, eid: int):
        e = db.get_expense(eid)
        db.delete_expense(eid)
        return back(f"/objects/{e['object_id']}#expenses" if e else "/")

    # ---------- склад ----------
    @r.get("/stock")
    async def stock_page(request: Request, item: int = 0):
        items = db.list_items()
        value = sum(max(it["balance"], 0) * (it["avg_cost"] or 0) for it in items)
        return render(request, "stock.html", items=items, low=[it for it in items if it["low"] or it["balance"] < 0],
                      moves=db.list_moves(150, item or None), sel=db.get_item(item) if item else None, stock_value=value)

    @r.post("/stock/items")
    async def stock_new_item(request: Request, name: str = Form(...), unit: str = Form("шт"), min_qty: str = Form("")):
        if name.strip():
            db.create_item(name, unit, num(min_qty))
            flash(request, f"Товар «{name.strip()}» добавлен")
        return back("/stock")

    @r.post("/stock/items/{iid}")
    async def stock_edit_item(request: Request, iid: int):
        f = await request.form()
        upd = {}
        if f.get("name", "").strip():
            upd["name"] = f["name"].strip()
        if f.get("unit") in db.UNITS:
            upd["unit"] = f["unit"]
        if "min_qty" in f:
            upd["min_qty"] = num(f.get("min_qty"))
        if f.get("is_panel") in ("0", "1"):
            upd["is_panel"] = int(f["is_panel"])
        if f.get("active") == "0":
            upd["active"] = 0
        if upd:
            db.update_item(iid, **upd)
        flash(request, "Сохранено")
        return back("/stock")

    @r.post("/stock/in")
    async def stock_in(request: Request, item_id: int = Form(...), qty: str = Form(...), price: str = Form(""),
                       currency: str = Form("UZS"), comment: str = Form("")):
        qv = num(qty)
        # для цен за единицу валюту выбирают явно (12 000 сум за метр — это не доллары)
        p = num(price.replace("$", "")) if price.strip() else None
        cur = "USD" if "$" in price or currency == "USD" else "UZS"
        if qv > 0:
            db.add_move(item_id, qv, "in", price=p or None, currency=cur if p else None, comment=comment.strip())
            it = db.get_item(item_id)
            flash(request, f"Принято: {it['name']} +{qv:g} {it['unit']} (остаток {it['balance']:g})")
        return back("/stock")

    @r.post("/stock/adjust")
    async def stock_adjust(request: Request, item_id: int = Form(...), actual: str = Form(...), comment: str = Form("")):
        it = db.get_item(item_id)
        if it and str(actual).strip():
            diff = num(actual) - it["balance"]
            if diff:
                db.add_move(item_id, diff, "adjust", comment=comment.strip() or "Инвентаризация")
            flash(request, f"{it['name']}: остаток {num(actual):g} {it['unit']}")
        return back("/stock")

    @r.post("/stock/moves/{mid}/delete")
    async def stock_del_move(request: Request, mid: int):
        m = db.delete_move(mid)
        ref = request.headers.get("referer", "")
        return back(f"/objects/{m['object_id']}#materials" if m and m["object_id"] and "/objects/" in ref else "/stock")

    @r.post("/objects/{oid}/materials")
    async def object_materials(request: Request, oid: int):
        f = await request.form()
        kind = f.get("kind", "out")
        iid, qv = int(f.get("item_id") or 0), num(f.get("qty"))
        if iid and qv > 0:
            if kind == "return":
                db.add_move(iid, qv, "return", object_id=oid, comment=f.get("comment", "").strip())
                flash(request, "Возврат на склад сохранён")
            else:
                flash(request, await botmod.apply_shipment(get_bot(), oid, [(iid, qv)], comment=f.get("comment", "").strip()))
        return back(f"/objects/{oid}#materials")

    # ---------- бригады ----------
    @r.get("/teams")
    async def teams_page(request: Request):
        teams = db.list_teams()
        for t in teams:
            t["members"] = db.team_members(t["id"])
        return render(request, "teams.html", teams=teams, users=db.all_users(),
                      bot_username=botmod.BOT_USERNAME, admin_ids=botmod.ADMIN_IDS)

    @r.post("/teams")
    async def create_team(request: Request, name: str = Form(...), kind: str = Form(...)):
        if kind in db.KINDS and name.strip():
            db.create_team(name.strip(), kind)
            flash(request, "Бригада создана — отправьте ссылку-приглашение рабочим")
        return back("/teams")

    @r.post("/teams/{tid}/rename")
    async def rename_team(tid: int, name: str = Form(...)):
        db.update_team(tid, name.strip())
        return back("/teams")

    @r.post("/teams/{tid}/regen")
    async def regen(request: Request, tid: int):
        db.regen_code(tid)
        flash(request, "Новая ссылка создана, старая больше не работает")
        return back("/teams")

    @r.post("/teams/{tid}/delete")
    async def delete_team(request: Request, tid: int):
        db.deactivate_team(tid)
        flash(request, "Бригада удалена (история расходов сохранена)")
        return back("/teams")

    @r.post("/teams/{tid}/members")
    async def add_member(tid: int, user_id: str = Form(...)):
        if int_or_none(user_id):
            db.add_member(tid, int(user_id))
        return back("/teams")

    @r.post("/teams/{tid}/members/{uid}/remove")
    async def remove_member(tid: int, uid: int):
        db.remove_member(tid, uid)
        return back("/teams")

    app.include_router(r)
    app.include_router(miniapp.create_router(get_bot))
    return app
