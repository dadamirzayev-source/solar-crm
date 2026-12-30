"""Telegram-бот для бригад, снабженца и руководителя. Языки: русский, oʻzbek (lotin), ўзбек (кирилл)."""
import logging
import os

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton as IB, InlineKeyboardMarkup,
                           KeyboardButton, MenuButtonWebApp, Message, ReplyKeyboardMarkup, WebAppInfo)

import db
from i18n import LANGS, all_variants, cat, t, unit

log = logging.getLogger("bot")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
CURRENCY = os.getenv("CURRENCY", "сум")
NOTIFY_EXPENSES = os.getenv("NOTIFY_ADMIN_EXPENSES", "1") == "1"
BOT_USERNAME = ""  # заполняется при запуске
WEBAPP_URL = os.getenv("WEBAPP_URL", "").rstrip("/")  # https-адрес сервера; пусто — Mini App выключен

router = Router()


# ---------- утилиты ----------
def money(v, lang=None):
    cur = CURRENCY if lang in (None, "ru") else t(lang, "currency")
    return f"{float(v or 0):,.0f}".replace(",", " ") + f" {cur}"


def cmoney(v, cur, lang=None):
    """Сумма в валюте: $3 000 или 36 000 000 сум."""
    if cur == "USD":
        return "$" + f"{float(v or 0):,.0f}".replace(",", " ")
    return money(v, lang)


def omoney(o, key, lang=None):
    return cmoney(o[key], o.get("currency", "UZS"), lang)


def kw_str(lang, v):
    return f"{v or 0:g} {t(lang, 'kw')}"


def parse_amount(text):
    try:
        v = float((text or "").replace(" ", "").replace("\u00a0", "").replace(",", "."))
        return v if v > 0 else None
    except ValueError:
        return None


def is_admin(tg_id):
    return tg_id in ADMIN_IDS


def is_supply(tg_id):
    u = db.q1("SELECT id FROM users WHERE tg_id=?", (tg_id,))
    return bool(u) and any(tm["kind"] == "supply" for tm in db.user_teams(u["id"]))


def qty_str(v, u, lg):
    return f"{v:g} {unit(lg, u)}"


def L(tg_id):
    return db.user_lang(tg_id)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu(tg_id):
    lg = L(tg_id)
    rows = [[KeyboardButton(text=t(lg, "btn_add"))],
            [KeyboardButton(text=t(lg, "btn_obj")), KeyboardButton(text=t(lg, "btn_exp"))]]
    if is_admin(tg_id):
        rows.append([KeyboardButton(text=t(lg, "btn_sum")), KeyboardButton(text=t(lg, "btn_debt"))])
    if is_admin(tg_id) or is_supply(tg_id):
        rows.append([KeyboardButton(text=t(lg, "btn_stock"))])
    rows.append([KeyboardButton(text=t(lg, "btn_lang"))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def cancel_kb(lg):
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=t(lg, "btn_cancel"))]], resize_keyboard=True)


def lang_kb():
    return kb([[IB(text=name, callback_data=f"lang:{code}")] for code, name in LANGS.items()])


def me(tg_user):
    return db.get_or_create_user(tg_user.id, tg_user.full_name, tg_user.username)


def has_access(u, tg_id):
    return is_admin(tg_id) or bool(db.user_teams(u["id"]))


def can_see_object(u, tg_id, obj):
    return obj and (is_admin(tg_id) or bool(db.user_roles_on_object(u["id"], obj)))


def obj_title(o):
    addr = f" — {o['address']}" if o.get("address") else ""
    return f"#{o['id']} {o['client_name'] or ''}{addr}"


MENU_TEXTS = set().union(*(all_variants(k) for k in
                          ["btn_add", "btn_obj", "btn_exp", "btn_sum", "btn_debt", "btn_lang", "btn_cancel",
                           "btn_stock"]))
NOT_MENU = ~F.text.in_(MENU_TEXTS)  # чтобы кнопки меню работали даже посреди ввода


def btn(key):
    """Фильтр нажатия кнопки меню на любом языке."""
    return F.text.in_(all_variants(key))


# ---------- Mini App ----------
def app_url():
    return f"{WEBAPP_URL}/app" if WEBAPP_URL.startswith("https://") else ""


async def set_menu_button(bot: Bot, chat_id=None, lang="ru"):
    """Кнопка «📱 Приложение» слева от поля ввода."""
    if not app_url():
        return
    try:
        await bot.set_chat_menu_button(chat_id=chat_id, menu_button=MenuButtonWebApp(
            text=t(lang, "btn_app"), web_app=WebAppInfo(url=app_url())))
    except Exception as e:
        log.warning("menu button: %s", e)


# ---------- рассылка: каждому на его языке ----------
async def send_each(bot: Bot, tg_ids, build):
    """build(lang) -> (text, markup|None)"""
    for tid in set(tg_ids):
        try:
            text, markup = build(L(tid))
            await bot.send_message(tid, text, reply_markup=markup)
        except Exception as e:  # пользователь мог заблокировать бота
            log.warning("send to %s failed: %s", tid, e)


async def notify_admins(bot, build):
    if bot:
        await send_each(bot, ADMIN_IDS, build)


# ---------- этапы работ (используется и ботом, и веб-панелью) ----------
ACTIONS = ["ship", "weld", "elec", "close"]


def action_label(lang, act):
    return t(lang, f"act_{act}")


def available_actions(obj, roles, admin):
    """Кнопка завершения есть у рабочего, пока ЕГО часть не отмечена (не зависит от ручной смены этапа)."""
    acts = []
    if obj["status"] == "closed":
        return acts
    if "supply" in roles or admin:  # отгрузок может быть несколько
        acts.append("ship")
    if not obj["welding_done_at"] and ("welding" in roles or (admin and obj["status"] == "welding")):
        acts.append("weld")
    if not obj["electric_done_at"] and ("electric" in roles or (admin and obj["status"] == "electric")):
        acts.append("elec")
    if obj["status"] == "ready" and admin:
        acts.append("close")
    return acts


def blocked_reason(obj, act, lang):
    """Кнопка видна, но нажимать ещё рано: электрик — только после сварки."""
    if act == "elec" and not obj["welding_done_at"] and obj["status"] == "welding":
        return t(lang, "weld_first")
    return None


async def apply_action(bot, act, oid, actor=None, lang="ru", qty=0, comment="", user_id=None):
    """Меняет этап объекта и рассылает уведомления. Возвращает текст результата на языке lang."""
    o = db.get_object(oid)
    if not o:
        return t(lang, "res_not_found")
    now = db.now()

    def who(lg):
        return actor or t(lg, "role_admin")

    if act == "ship":
        db.add_shipment(oid, qty, comment, user_id)
        total = db.get_object(oid)["shipped_qty"]
        note = f"\n📝 {comment}" if comment else ""
        if bot:  # сварщики этого объекта + руководитель
            build = lambda lg: (t(lg, "n_shipped", qty=qty, obj=obj_title(o), actor=who(lg),
                                  comment=note, total=total), None)
            await send_each(bot, db.team_tg_ids(o["welding_team_id"]), build)
            await notify_admins(bot, build)
        return t(lang, "res_shipped", qty=qty)
    if act == "weld":
        if o["welding_done_at"]:
            return t(lang, "res_weld_closed")
        upd = {"welding_done_at": now}
        if o["status"] == "welding":
            upd["status"] = "electric"  # объект переходит к электромонтажу
        db.set_object(oid, **upd)
        if bot:
            await send_each(bot, db.team_tg_ids(o["electric_team_id"]), lambda lg: (
                t(lg, "n_weld_to_elec", obj=obj_title(o), phone=o["phone"] or "-", kw=kw_str(lg, o["kw"])), None))
            await notify_admins(bot, lambda lg: (t(lg, "n_weld_admin", actor=who(lg), obj=obj_title(o)), None))
        return t(lang, "res_weld_done")
    if act == "elec":
        if o["electric_done_at"]:
            return t(lang, "res_not_elec")
        if blocked_reason(o, "elec", lang):
            return blocked_reason(o, "elec", lang)
        upd = {"electric_done_at": now}
        if o["status"] in ("welding", "electric"):
            upd["status"] = "ready"  # объект готов к сдаче
        db.set_object(oid, **upd)
        if bot:
            await notify_admins(bot, lambda lg: (
                t(lg, "n_elec_admin", actor=who(lg), obj=obj_title(o), price=omoney(o, "price", lg),
                  paid=omoney(o, "paid", lg), debt=omoney(o, "debt", lg)),
                kb([[IB(text=t(lg, "btn_mark_closed"), callback_data=f"ok:close:{oid}")]])))
        return t(lang, "res_elec_done")
    if act == "close":
        db.set_object(oid, status="closed", closed_at=now)
        return t(lang, "res_closed")
    return "?"


async def apply_shipment(bot, oid, lines, actor=None, lang="ru", comment="", user_id=None):
    """lines: [(item_id, qty>0)] — списываем со склада на объект и уведомляем сварщиков и руководителя."""
    o = db.get_object(oid)
    lines = [(int(i), float(q)) for i, q in lines if float(q) > 0]
    if not o or not lines:
        return t(lang, "ship_empty_cart")
    for iid, qv in lines:
        db.add_move(iid, -qv, "out", object_id=oid, user_id=user_id, comment=comment)
    items = {it["id"]: it for it in db.list_items(active=False)}
    note = f"\n📝 {comment}" if comment else ""
    if bot:
        def build(lg):
            body = "\n".join(f"• {items[i]['name']} — {qty_str(qv, items[i]['unit'], lg)}" for i, qv in lines)
            return t(lg, "n_shipped_items", obj=obj_title(o), actor=actor or t(lg, "role_admin"),
                     lines=body, comment=note), loc_kb(o, lg)
        await send_each(bot, db.team_tg_ids(o["welding_team_id"]), build)
        await notify_admins(bot, build)
        for iid, _ in lines:  # предупреждение, если товар заканчивается
            it = items[iid]
            if it["min_qty"] and it["balance"] <= it["min_qty"]:
                await notify_admins(bot, lambda lg, it=it: (
                    t(lg, "low_stock", item=it["name"], bal=qty_str(it["balance"], it["unit"], lg)), None))
    return t(lang, "res_shipped_items", n=len(lines))


async def notify_new_expense(bot, u, e):
    await notify_admins(bot, lambda alg: (
        t(alg, "admin_new_exp", name=u["name"], team=e["team_name"] or "", line=expense_line(e, alg)), None))


def loc_kb(o, lg):
    if o.get("lat") is None or o.get("lon") is None:
        return None
    return kb([[IB(text=t(lg, "btn_location"), callback_data=f"loc:{o['id']}")]])


def maps_links(o):
    return (f"https://maps.google.com/?q={o['lat']},{o['lon']}",
            f"https://yandex.uz/maps/?pt={o['lon']},{o['lat']}&z=17&l=map")


async def notify_new_object(bot, o):
    """Вызывается веб-панелью при создании объекта."""
    for k in db.KINDS:
        await send_each(bot, db.team_tg_ids(o[f"{k}_team_id"]), lambda lg: (
            t(lg, "n_new_object", obj=obj_title(o), phone=o["phone"] or "-", kw=kw_str(lg, o["kw"])), loc_kb(o, lg)))


# ---------- FSM ----------
class AddExp(StatesGroup):
    amount = State()
    category = State()
    comment = State()


class Ship(StatesGroup):
    qty = State()
    comment = State()


class ShipItems(StatesGroup):
    pick = State()
    qty = State()
    comment = State()


class EditExp(StatesGroup):
    amount = State()
    comment = State()


# ---------- старт и язык ----------
async def show_home(msg: Message, tg_id, u):
    lg = L(tg_id)
    if not has_access(u, tg_id):
        await msg.answer(t(lg, "no_access", id=tg_id))
        return
    teams = ", ".join(tm["name"] for tm in db.user_teams(u["id"])) or "—"
    role = t(lg, "role_admin") if is_admin(tg_id) else t(lg, "role_team", teams=teams)
    await msg.answer(t(lg, "hello", name=u["name"], role=role), reply_markup=menu(tg_id))
    if app_url():
        await set_menu_button(msg.bot, tg_id, lg)
        await msg.answer(t(lg, "open_app"), reply_markup=kb([[IB(text=t(lg, "btn_app"), web_app=WebAppInfo(url=app_url()))]]))


@router.message(CommandStart())
async def start(m: Message, command: CommandObject, state: FSMContext, bot: Bot):
    await state.clear()
    u = me(m.from_user)
    code = (command.args or "").strip()
    if code:
        team = db.team_by_code(code)
        lg = L(m.from_user.id)
        if team:
            db.add_member(team["id"], u["id"])
            await m.answer(t(lg, "joined", team=team["name"], kind=t(lg, f"k_{team['kind']}")))
            await notify_admins(bot, lambda alg: (t(alg, "admin_joined", name=u["name"], team=team["name"]), None))
        else:
            await m.answer(t(lg, "bad_invite"))
    if not u.get("lang"):  # первый вход — сначала выбор языка
        await m.answer("🌐 Выберите язык / Tilni tanlang / Тилни танланг", reply_markup=lang_kb())
        return
    await show_home(m, m.from_user.id, u)


@router.message(Command("lang"))
@router.message(btn("btn_lang"))
async def lang_menu(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("🌐 Выберите язык / Tilni tanlang / Тилни танланг", reply_markup=lang_kb())


@router.callback_query(F.data.startswith("lang:"))
async def lang_set(c: CallbackQuery):
    code = c.data[5:]
    if code not in LANGS:
        return await c.answer()
    u = me(c.from_user)
    db.set_lang(c.from_user.id, code)
    await c.message.edit_text(t(code, "lang_set"))
    await show_home(c.message, c.from_user.id, u)
    await c.answer()


@router.message(Command("cancel"))
@router.message(btn("btn_cancel"))
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(t(L(m.from_user.id), "cancelled"), reply_markup=menu(m.from_user.id))


# ---------- добавление расхода ----------
@router.message(btn("btn_add"))
async def add_start(m: Message, state: FSMContext):
    await state.clear()
    u, lg = me(m.from_user), L(m.from_user.id)
    if not has_access(u, m.from_user.id):
        return await m.answer(t(lg, "no_access_short"))
    objs = (db.list_objects(active_only=True) if is_admin(m.from_user.id)
            else db.objects_for_user(u["id"]))
    if not objs:
        return await m.answer(t(lg, "no_active"))
    rows = [[IB(text=obj_title(o)[:60], callback_data=f"ae:{o['id']}")] for o in objs[:60]]
    await m.answer(t(lg, "pick_obj"), reply_markup=kb(rows))


@router.callback_query(F.data.startswith("ae:"))
async def add_pick_obj(c: CallbackQuery, state: FSMContext):
    oid = int(c.data[3:])
    u, obj, lg = me(c.from_user), db.get_object(oid), L(c.from_user.id)
    if not can_see_object(u, c.from_user.id, obj) or obj["status"] == "closed":
        return await c.answer(t(lg, "no_obj_access"), show_alert=True)
    roles = db.user_roles_on_object(u["id"], obj)
    team_id = None if is_admin(c.from_user.id) else next(iter(roles.values()))
    await state.set_state(AddExp.amount)
    await state.update_data(object_id=oid, team_id=team_id)
    await c.message.answer(t(lg, "enter_amount", obj=obj_title(obj)), reply_markup=cancel_kb(lg))
    await c.answer()


@router.message(AddExp.amount, NOT_MENU)
async def add_amount(m: Message, state: FSMContext):
    lg = L(m.from_user.id)
    amount = parse_amount(m.text)
    if not amount:
        return await m.answer(t(lg, "bad_amount"))
    await state.update_data(amount=amount)
    await state.set_state(AddExp.category)
    rows = [[IB(text=cat(lg, c), callback_data=f"cat:{i}")] for i, c in enumerate(db.CATEGORIES)]
    await m.answer(t(lg, "choose_cat", amount=money(amount, lg)), reply_markup=kb(rows))


@router.callback_query(AddExp.category, F.data.startswith("cat:"))
async def add_category(c: CallbackQuery, state: FSMContext):
    lg = L(c.from_user.id)
    await state.update_data(category=db.CATEGORIES[int(c.data[4:])])
    await state.set_state(AddExp.comment)
    await c.message.answer(t(lg, "enter_comment"),
                           reply_markup=kb([[IB(text=t(lg, "no_comment"), callback_data="nocomment")]]))
    await c.answer()


def expense_line(e, lg):
    edited = t(lg, "edited") if e["updated_at"] and e["updated_at"] != e["created_at"] else ""
    return (f"#{e['id']} · {e['created_at']}{edited}\n🏗 #{e['object_id']} {e['client_name'] or ''}\n"
            f"💵 {money(e['amount'], lg)} · {cat(lg, e['category'])}\n"
            + (f"📝 {e['comment']}\n" if e["comment"] else "")
            + f"👤 {e['user_name'] or t(lg, 'role_admin')}")


async def _save_expense(msg: Message, tg_user, state: FSMContext, bot: Bot, comment):
    d = await state.get_data()
    await state.clear()
    u, lg = me(tg_user), L(tg_user.id)
    eid = db.add_expense(d["object_id"], d["team_id"], u["id"], d["amount"], d["category"], comment)
    e = db.get_expense(eid)
    await msg.answer(t(lg, "saved", line=expense_line(e, lg)), reply_markup=menu(tg_user.id))
    await msg.answer(t(lg, "if_mistake"), reply_markup=kb([[IB(text=t(lg, "btn_edit"), callback_data=f"ee:{eid}")]]))
    if NOTIFY_EXPENSES and not is_admin(tg_user.id):
        await notify_new_expense(bot, u, e)


@router.message(AddExp.comment, NOT_MENU)
async def add_comment(m: Message, state: FSMContext, bot: Bot):
    await _save_expense(m, m.from_user, state, bot, (m.text or "").strip())


@router.callback_query(AddExp.comment, F.data == "nocomment")
async def add_nocomment(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await _save_expense(c.message, c.from_user, state, bot, "")


# ---------- мои расходы и редактирование ----------
@router.message(btn("btn_exp"))
async def my_expenses(m: Message, state: FSMContext):
    await state.clear()
    u, lg = me(m.from_user), L(m.from_user.id)
    if not has_access(u, m.from_user.id):
        return await m.answer(t(lg, "no_access_short"))
    items = db.expenses_for_user(u["id"], 20)
    if not items:
        return await m.answer(t(lg, "no_expenses"))
    await m.answer(t(lg, "last_exp", n=len(items), total=money(sum(e["amount"] for e in items), lg)))
    for e in items:
        markup = None
        if e["user_id"] == u["id"] and (e["object_status"] != "closed" or is_admin(m.from_user.id)):
            markup = kb([[IB(text=t(lg, "btn_edit"), callback_data=f"ee:{e['id']}")]])
        await m.answer(expense_line(e, lg), reply_markup=markup)


def can_edit(u, tg_id, e):
    if not e:
        return False
    if is_admin(tg_id):
        return True
    return e["user_id"] == u["id"] and e["object_status"] != "closed"


@router.callback_query(F.data.startswith("ee:"))
async def edit_menu(c: CallbackQuery, state: FSMContext):
    eid = int(c.data[3:])
    u, e, lg = me(c.from_user), db.get_expense(eid), L(c.from_user.id)
    if not can_edit(u, c.from_user.id, e):
        return await c.answer(t(lg, "cant_edit"), show_alert=True)
    await state.clear()
    await c.message.answer(expense_line(e, lg), reply_markup=kb([
        [IB(text=t(lg, "e_amount"), callback_data=f"es:{eid}"), IB(text=t(lg, "e_comment"), callback_data=f"ec:{eid}")],
        [IB(text=t(lg, "e_cat"), callback_data=f"ek:{eid}"), IB(text=t(lg, "e_del"), callback_data=f"xd:{eid}")],
    ]))
    await c.answer()


@router.callback_query(F.data.startswith(("es:", "ec:")))
async def edit_field(c: CallbackQuery, state: FSMContext):
    eid, lg = int(c.data[3:]), L(c.from_user.id)
    if not can_edit(me(c.from_user), c.from_user.id, db.get_expense(eid)):
        return await c.answer(t(lg, "cant_edit"), show_alert=True)
    await state.update_data(eid=eid)
    if c.data.startswith("es:"):
        await state.set_state(EditExp.amount)
        await c.message.answer(t(lg, "new_amount"), reply_markup=cancel_kb(lg))
    else:
        await state.set_state(EditExp.comment)
        await c.message.answer(t(lg, "new_comment"), reply_markup=cancel_kb(lg))
    await c.answer()


@router.message(EditExp.amount, NOT_MENU)
async def edit_amount(m: Message, state: FSMContext):
    lg = L(m.from_user.id)
    amount = parse_amount(m.text)
    if not amount:
        return await m.answer(t(lg, "bad_amount"))
    eid = (await state.get_data())["eid"]
    await state.clear()
    db.update_expense(eid, amount=amount)
    await m.answer(t(lg, "amount_changed") + "\n" + expense_line(db.get_expense(eid), lg),
                   reply_markup=menu(m.from_user.id))


@router.message(EditExp.comment, NOT_MENU)
async def edit_comment(m: Message, state: FSMContext):
    lg = L(m.from_user.id)
    eid = (await state.get_data())["eid"]
    await state.clear()
    db.update_expense(eid, comment=(m.text or "").strip())
    await m.answer(t(lg, "comment_changed") + "\n" + expense_line(db.get_expense(eid), lg),
                   reply_markup=menu(m.from_user.id))


@router.callback_query(F.data.startswith("ek:"))
async def edit_cat_menu(c: CallbackQuery):
    eid, lg = int(c.data[3:]), L(c.from_user.id)
    rows = [[IB(text=cat(lg, x), callback_data=f"eks:{eid}:{i}")] for i, x in enumerate(db.CATEGORIES)]
    await c.message.answer(t(lg, "new_cat"), reply_markup=kb(rows))
    await c.answer()


@router.callback_query(F.data.startswith("eks:"))
async def edit_cat(c: CallbackQuery):
    _, eid, i = c.data.split(":")
    lg = L(c.from_user.id)
    if not can_edit(me(c.from_user), c.from_user.id, db.get_expense(int(eid))):
        return await c.answer(t(lg, "cant_edit"), show_alert=True)
    db.update_expense(int(eid), category=db.CATEGORIES[int(i)])
    await c.message.answer(t(lg, "cat_changed") + "\n" + expense_line(db.get_expense(int(eid)), lg))
    await c.answer()


@router.callback_query(F.data.startswith("xd:"))
async def del_ask(c: CallbackQuery):
    eid, lg = int(c.data[3:]), L(c.from_user.id)
    await c.message.answer(t(lg, "del_ask", id=eid), reply_markup=kb([[
        IB(text=t(lg, "yes_del"), callback_data=f"xdy:{eid}"), IB(text=t(lg, "no"), callback_data="noop")]]))
    await c.answer()


@router.callback_query(F.data.startswith("xdy:"))
async def del_yes(c: CallbackQuery):
    eid, lg = int(c.data[4:]), L(c.from_user.id)
    if not can_edit(me(c.from_user), c.from_user.id, db.get_expense(eid)):
        return await c.answer(t(lg, "cant_delete"), show_alert=True)
    db.delete_expense(eid)
    await c.message.edit_text(t(lg, "deleted", id=eid))
    await c.answer()


@router.callback_query(F.data == "noop")
async def noop(c: CallbackQuery):
    await c.message.delete()
    await c.answer(t(L(c.from_user.id), "cancelled"))


# ---------- объекты и этапы ----------
@router.message(btn("btn_obj"))
async def my_objects(m: Message, state: FSMContext):
    await state.clear()
    u, lg = me(m.from_user), L(m.from_user.id)
    admin = is_admin(m.from_user.id)
    if not has_access(u, m.from_user.id):
        return await m.answer(t(lg, "no_access_short"))
    objs = db.list_objects(active_only=True) if admin else db.objects_for_user(u["id"])
    if not objs:
        return await m.answer(t(lg, "no_active"))
    for o in objs[:25]:
        roles = db.user_roles_on_object(u["id"], o)
        text = (f"🏗 {obj_title(o)}\n📞 {o['phone'] or '-'}\n⚡ {kw_str(lg, o['kw'])}\n"
                + t(lg, "stage", stage=t(lg, f"st_{o['status']}"))
                + (t(lg, "shipped_mark", qty=f"{o['shipped_qty']:g}") if o["shipped_qty"] else ""))
        if admin:
            text += "\n\n" + t(lg, "admin_card", price=omoney(o, "price", lg), paid=omoney(o, "paid", lg),
                               debt=omoney(o, "debt", lg), spent=money(o["spent"], lg))
        else:
            spent = db.team_spent_on_object(o["id"], list(roles.values()))
            text += "\n" + t(lg, "team_spent", sum=money(spent, lg))
        if not admin and (("welding" in roles and o["welding_done_at"]) or ("electric" in roles and o["electric_done_at"])):
            text += "\n" + t(lg, "stage_done")
        rows = [[IB(text=action_label(lg, a), callback_data=f"do:{a}:{o['id']}")]
                for a in available_actions(o, roles, admin)]
        if o.get("lat") is not None:
            rows.append([IB(text=t(lg, "btn_location"), callback_data=f"loc:{o['id']}")])
        await m.answer(text, reply_markup=kb(rows) if rows else None)


@router.callback_query(F.data.startswith("do:ship:"))
async def ship_start(c: CallbackQuery, state: FSMContext):
    oid, lg = int(c.data.split(":")[2]), L(c.from_user.id)
    u, o = me(c.from_user), db.get_object(oid)
    roles = db.user_roles_on_object(u["id"], o) if o else {}
    if not o or "ship" not in available_actions(o, roles, is_admin(c.from_user.id)):
        return await c.answer(t(lg, "not_available"), show_alert=True)
    await c.answer()
    if db.list_items():  # есть товары на складе — отгрузка списком
        await state.set_state(ShipItems.pick)
        await state.update_data(oid=oid, cart={})
        await c.message.answer("🚚", reply_markup=cancel_kb(lg))
        return await show_cart(c.message, state, lg)
    await state.set_state(Ship.qty)
    await state.update_data(oid=oid)
    await c.message.answer(t(lg, "ship_qty", obj=obj_title(o)), reply_markup=cancel_kb(lg))


async def show_cart(msg: Message, state: FSMContext, lg, edit=False):
    d = await state.get_data()
    o, cart = db.get_object(d["oid"]), d.get("cart", {})
    items = db.list_items()
    by_id = {it["id"]: it for it in items}
    text = t(lg, "ship_pick", obj=obj_title(o))
    if cart:
        text += "\n\n" + t(lg, "ship_cart") + "\n" + "\n".join(
            f"• {by_id[int(i)]['name']} — {qty_str(qv, by_id[int(i)]['unit'], lg)}" for i, qv in cart.items() if int(i) in by_id)
    rows = [[IB(text=f"{'✔️ ' if str(it['id']) in cart else ''}{it['name']} · {qty_str(it['balance'], it['unit'], lg)}"[:60],
                callback_data=f"si:{it['id']}")] for it in items[:40]]
    rows.append([IB(text=t(lg, "btn_done"), callback_data="si_done"), IB(text=t(lg, "btn_clear"), callback_data="si_clear")])
    if edit:
        try:
            return await msg.edit_text(text, reply_markup=kb(rows))
        except Exception:
            pass
    await msg.answer(text, reply_markup=kb(rows))


@router.callback_query(ShipItems.pick, F.data.startswith("si:"))
async def ship_item(c: CallbackQuery, state: FSMContext):
    lg, it = L(c.from_user.id), db.get_item(int(c.data[3:]))
    if not it:
        return await c.answer()
    await state.update_data(item=it["id"])
    await state.set_state(ShipItems.qty)
    await c.message.answer(t(lg, "ship_item_qty", item=it["name"], unit=unit(lg, it["unit"]),
                             bal=qty_str(it["balance"], it["unit"], lg)))
    await c.answer()


@router.message(ShipItems.qty, NOT_MENU)
async def ship_item_qty(m: Message, state: FSMContext):
    lg = L(m.from_user.id)
    v = parse_amount(m.text)
    if not v:
        return await m.answer(t(lg, "bad_qty"))
    d = await state.get_data()
    cart = dict(d.get("cart", {}))
    cart[str(d["item"])] = v
    await state.update_data(cart=cart)
    await state.set_state(ShipItems.pick)
    it = db.get_item(d["item"])
    if it and it["balance"] - v < 0:
        await m.answer(t(lg, "ship_minus", item=it["name"], bal=qty_str(it["balance"] - v, it["unit"], lg)))
    await show_cart(m, state, lg)


@router.callback_query(ShipItems.pick, F.data == "si_clear")
async def ship_clear(c: CallbackQuery, state: FSMContext):
    await state.update_data(cart={})
    await show_cart(c.message, state, L(c.from_user.id), edit=True)
    await c.answer()


@router.callback_query(ShipItems.pick, F.data == "si_done")
async def ship_done(c: CallbackQuery, state: FSMContext):
    lg = L(c.from_user.id)
    if not (await state.get_data()).get("cart"):
        return await c.answer(t(lg, "ship_empty_cart"), show_alert=True)
    await state.set_state(ShipItems.comment)
    await c.message.answer(t(lg, "ship_comment"),
                           reply_markup=kb([[IB(text=t(lg, "no_comment"), callback_data="si_nocomment")]]))
    await c.answer()


async def _ship_items_save(msg: Message, tg_user, state: FSMContext, bot: Bot, comment):
    d = await state.get_data()
    await state.clear()
    u, lg = me(tg_user), L(tg_user.id)
    result = await apply_shipment(bot, d["oid"], list(d["cart"].items()), actor=u["name"], lang=lg,
                                  comment=comment, user_id=u["id"])
    await msg.answer(f"✅ {result}", reply_markup=menu(tg_user.id))


@router.message(ShipItems.comment, NOT_MENU)
async def ship_items_comment(m: Message, state: FSMContext, bot: Bot):
    await _ship_items_save(m, m.from_user, state, bot, (m.text or "").strip())


@router.callback_query(ShipItems.comment, F.data == "si_nocomment")
async def ship_items_nocomment(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await _ship_items_save(c.message, c.from_user, state, bot, "")


@router.message(btn("btn_stock"))
async def stock_view(m: Message, state: FSMContext):
    await state.clear()
    lg = L(m.from_user.id)
    if not (is_admin(m.from_user.id) or is_supply(m.from_user.id)):
        return
    items = db.list_items()
    if not items:
        return await m.answer(t(lg, "stock_empty"))
    lines = [f"{'🔴' if it['balance'] < 0 else ('🟠' if it['low'] else '🟢')} {it['name']} — "
             f"{qty_str(it['balance'], it['unit'], lg)}" for it in items]
    await m.answer(t(lg, "stock_title") + "\n\n" + "\n".join(lines))


@router.message(Ship.qty, NOT_MENU)
async def ship_qty(m: Message, state: FSMContext):
    lg = L(m.from_user.id)
    txt = (m.text or "").replace(" ", "")
    if not txt.isdigit() or int(txt) <= 0:
        return await m.answer(t(lg, "bad_qty"))
    await state.update_data(qty=int(txt))
    await state.set_state(Ship.comment)
    await m.answer(t(lg, "ship_comment"),
                   reply_markup=kb([[IB(text=t(lg, "no_comment"), callback_data="ship_nocomment")]]))


async def _ship_save(msg: Message, tg_user, state: FSMContext, bot: Bot, comment):
    d = await state.get_data()
    await state.clear()
    u, lg = me(tg_user), L(tg_user.id)
    result = await apply_action(bot, "ship", d["oid"], actor=u["name"], lang=lg,
                                qty=d["qty"], comment=comment, user_id=u["id"])
    await msg.answer(f"✅ {result}", reply_markup=menu(tg_user.id))


@router.message(Ship.comment, NOT_MENU)
async def ship_comment(m: Message, state: FSMContext, bot: Bot):
    await _ship_save(m, m.from_user, state, bot, (m.text or "").strip())


@router.callback_query(Ship.comment, F.data == "ship_nocomment")
async def ship_nocomment(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await _ship_save(c.message, c.from_user, state, bot, "")


@router.callback_query(F.data.startswith("do:"))
async def action_ask(c: CallbackQuery):
    _, act, oid = c.data.split(":")
    lg = L(c.from_user.id)
    o = db.get_object(int(oid))
    if o and blocked_reason(o, act, lg):
        return await c.answer(blocked_reason(o, act, lg), show_alert=True)
    await c.message.answer(t(lg, "confirm", act=action_label(lg, act), id=oid), reply_markup=kb([[
        IB(text=t(lg, "btn_confirm"), callback_data=f"ok:{act}:{oid}"),
        IB(text=t(lg, "btn_no"), callback_data="noop")]]))
    await c.answer()


@router.callback_query(F.data.startswith("ok:"))
async def action_do(c: CallbackQuery, bot: Bot):
    _, act, oid = c.data.split(":")
    u, o, lg = me(c.from_user), db.get_object(int(oid)), L(c.from_user.id)
    admin = is_admin(c.from_user.id)
    roles = db.user_roles_on_object(u["id"], o) if o else {}
    if not o or act == "ship" or act not in available_actions(o, roles, admin):
        return await c.answer(t(lg, "not_available"), show_alert=True)
    if blocked_reason(o, act, lg):
        return await c.answer(blocked_reason(o, act, lg), show_alert=True)
    result = await apply_action(bot, act, int(oid), actor=u["name"], lang=lg)
    await c.message.edit_text(f"✅ {result}")
    await c.answer()


# ---------- геолокация ----------
@router.callback_query(F.data.startswith("loc:"))
async def send_loc(c: CallbackQuery, bot: Bot):
    o, lg = db.get_object(int(c.data[4:])), L(c.from_user.id)
    if not can_see_object(me(c.from_user), c.from_user.id, o) or o["lat"] is None:
        return await c.answer(t(lg, "no_obj_access"), show_alert=True)
    g, y = maps_links(o)
    await bot.send_location(c.from_user.id, o["lat"], o["lon"])
    await c.message.answer(f"📍 {obj_title(o)}", reply_markup=kb([[IB(text="Google Maps", url=g), IB(text="Yandex", url=y)]]))
    await c.answer()


@router.message(F.location)
async def got_location(m: Message, state: FSMContext):
    """Руководитель отправляет свою геопозицию → выбирает объект, к которому её привязать."""
    lg = L(m.from_user.id)
    if not is_admin(m.from_user.id):
        return
    await state.clear()
    await state.update_data(lat=m.location.latitude, lon=m.location.longitude)
    objs = db.list_objects(active_only=True)
    if not objs:
        return await m.answer(t(lg, "no_active"))
    rows = [[IB(text=obj_title(o)[:60], callback_data=f"setloc:{o['id']}")] for o in objs[:60]]
    await m.answer(t(lg, "loc_pick"), reply_markup=kb(rows))


@router.callback_query(F.data.startswith("setloc:"))
async def set_loc(c: CallbackQuery, state: FSMContext):
    lg = L(c.from_user.id)
    d = await state.get_data()
    if not is_admin(c.from_user.id) or "lat" not in d:
        return await c.answer(t(lg, "not_available"), show_alert=True)
    oid = int(c.data[7:])
    db.set_object(oid, lat=d["lat"], lon=d["lon"])
    await state.clear()
    await c.message.edit_text(t(lg, "loc_saved", obj=obj_title(db.get_object(oid))))
    await c.answer()


# ---------- руководитель ----------
@router.message(Command("backup"))
async def backup_now(m: Message, bot: Bot):
    if not is_admin(m.from_user.id):
        return
    import backup
    await m.answer("💾 Готовлю копию базы…")
    await backup.send(bot, [m.from_user.id])

@router.message(btn("btn_sum"))
async def summary(m: Message, state: FSMContext):
    await state.clear()
    if not is_admin(m.from_user.id):
        return
    lg = L(m.from_user.id)
    objs = db.list_objects()
    active = [o for o in objs if o["status"] != "closed"]
    tt = db.totals(objs)
    lines = [f"{t(lg, f'st_{s}')}: {sum(1 for o in objs if o['status'] == s)}" for s in db.STATUSES]
    await m.answer(t(lg, "sum_title") + "\n" + "\n".join(lines) + "\n\n" + t(
        lg, "sum_body", n=len(objs), a=len(active), kw=kw_str(lg, tt["kw"]), price=money(tt["price"], lg),
        paid=money(tt["paid"], lg), debt=money(tt["debt"], lg), spent=money(tt["spent"], lg),
        profit=money(tt["profit"], lg)))


@router.message(btn("btn_debt"))
async def debts(m: Message, state: FSMContext):
    await state.clear()
    if not is_admin(m.from_user.id):
        return
    lg = L(m.from_user.id)
    objs = sorted([o for o in db.list_objects() if o["debt"] > 0], key=lambda o: -o["debt"])
    if not objs:
        return await m.answer(t(lg, "no_debts"))
    lines = [f"#{o['id']} {o['client_name']} ({o['phone'] or '-'}) — {omoney(o, 'debt', lg)}" for o in objs[:40]]
    await m.answer(t(lg, "debts_title", n=len(objs), total=money(sum(o["debt_uzs"] for o in objs), lg))
                   + "\n\n" + "\n".join(lines))
