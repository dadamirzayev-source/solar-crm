"""Telegram-бот для бригад, снабженца и руководителя."""
import logging
import os

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton as IB, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup)

import db

log = logging.getLogger("bot")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
CURRENCY = os.getenv("CURRENCY", "сум")
NOTIFY_EXPENSES = os.getenv("NOTIFY_ADMIN_EXPENSES", "1") == "1"
BOT_USERNAME = ""  # заполняется при запуске

router = Router()

BTN_ADD, BTN_OBJ, BTN_EXP = "➕ Добавить расход", "🏗 Мои объекты", "🧾 Мои расходы"
BTN_SUM, BTN_DEBT, BTN_CANCEL = "📊 Сводка", "💰 Долги", "❌ Отмена"


def money(v):
    return f"{float(v or 0):,.0f}".replace(",", " ") + f" {CURRENCY}"


def parse_amount(text):
    try:
        v = float((text or "").replace(" ", "").replace(" ", "").replace(",", "."))
        return v if v > 0 else None
    except ValueError:
        return None


def is_admin(tg_id):
    return tg_id in ADMIN_IDS


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu(tg_id):
    rows = [[KeyboardButton(text=BTN_ADD)],
            [KeyboardButton(text=BTN_OBJ), KeyboardButton(text=BTN_EXP)]]
    if is_admin(tg_id):
        rows.append([KeyboardButton(text=BTN_SUM), KeyboardButton(text=BTN_DEBT)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


CANCEL_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_CANCEL)]], resize_keyboard=True)


def me(tg_user):
    return db.get_or_create_user(tg_user.id, tg_user.full_name, tg_user.username)


def has_access(u, tg_id):
    return is_admin(tg_id) or bool(db.user_teams(u["id"]))


def can_see_object(u, tg_id, obj):
    return obj and (is_admin(tg_id) or bool(db.user_roles_on_object(u["id"], obj)))


async def send_many(bot: Bot, tg_ids, text, markup=None):
    for tid in set(tg_ids):
        try:
            await bot.send_message(tid, text, reply_markup=markup)
        except Exception as e:  # пользователь мог заблокировать бота
            log.warning("send to %s failed: %s", tid, e)


async def notify_admins(bot, text, markup=None):
    if bot:
        await send_many(bot, ADMIN_IDS, text, markup)


# ---------- этапы работ (используется и ботом, и веб-панелью) ----------
ACTIONS = {
    "ship": ("🚚 Панели отгружены", "supply"),
    "weld": ("✅ Сварка завершена", "welding"),
    "elec": ("✅ Монтаж завершён", "electric"),
    "close": ("🏁 Объект сдан", None),
}


def available_actions(obj, roles, admin):
    acts = []
    if not obj["shipped_at"] and obj["status"] != "closed" and ("supply" in roles or admin):
        acts.append("ship")
    if obj["status"] == "welding" and ("welding" in roles or admin):
        acts.append("weld")
    if obj["status"] == "electric" and ("electric" in roles or admin):
        acts.append("elec")
    if obj["status"] == "ready" and admin:
        acts.append("close")
    return acts


def obj_title(o):
    return f"#{o['id']} {o['client_name'] or ''} — {o['address'] or ''}"


async def apply_action(bot, act, oid, actor="Руководитель"):
    """Меняет этап объекта и рассылает уведомления. Возвращает текст результата."""
    o = db.get_object(oid)
    if not o:
        return "Объект не найден"
    t = db.now()
    if act == "ship":
        db.set_object(oid, shipped_at=t)
        text = f"🚚 Панели для объекта {obj_title(o)} отгружены со склада ({actor})."
        if bot:
            await send_many(bot, db.team_tg_ids(o["welding_team_id"]), text)
            await notify_admins(bot, text)
        return "Отметка об отгрузке сохранена"
    if act == "weld":
        if o["status"] != "welding":
            return "Этап сварки уже закрыт"
        db.set_object(oid, status="electric", welding_done_at=t)
        if bot:
            card = (f"🔔 Сварка завершена — можно начинать электромонтаж\n{obj_title(o)}\n"
                    f"📞 {o['phone'] or '-'}\n⚡ {o['kw'] or 0:g} кВт")
            await send_many(bot, db.team_tg_ids(o["electric_team_id"]), card)
            await notify_admins(bot, f"✅ {actor}: сварка завершена на {obj_title(o)}")
        return "Сварка завершена, электромонтажники уведомлены"
    if act == "elec":
        if o["status"] != "electric":
            return "Сейчас не этап электромонтажа"
        db.set_object(oid, status="ready", electric_done_at=t)
        if bot:
            await notify_admins(
                bot,
                f"🏁 Монтаж завершён ({actor}). Объект готов к сдаче:\n{obj_title(o)}\n"
                f"Договор: {money(o['price'])}\nОплачено: {money(o['paid'])}\n"
                f"Остаток клиента: {money(o['debt'])}",
                kb([[IB(text="🏁 Отметить «Сдан»", callback_data=f"ok:close:{oid}")]]))
        return "Монтаж завершён, руководитель уведомлён"
    if act == "close":
        db.set_object(oid, status="closed", closed_at=t)
        return "Объект сдан"
    return "Неизвестное действие"


# ---------- FSM ----------
class AddExp(StatesGroup):
    amount = State()
    category = State()
    comment = State()


class EditExp(StatesGroup):
    amount = State()
    comment = State()


@router.message(CommandStart())
async def start(m: Message, command: CommandObject, state: FSMContext, bot: Bot):
    await state.clear()
    u = me(m.from_user)
    code = (command.args or "").strip()
    if code:
        team = db.team_by_code(code)
        if team:
            db.add_member(team["id"], u["id"])
            await m.answer(f"✅ Вы добавлены: {team['name']} ({db.KINDS[team['kind']]})")
            await notify_admins(bot, f"👤 {u['name']} присоединился к «{team['name']}»")
        else:
            await m.answer("Ссылка-приглашение недействительна. Попросите новую у руководителя.")
    if not has_access(u, m.from_user.id):
        await m.answer("Доступа пока нет. Попросите у руководителя ссылку-приглашение в бригаду.\n"
                       f"Ваш Telegram ID: {m.from_user.id}")
        return
    teams = ", ".join(t["name"] for t in db.user_teams(u["id"])) or "—"
    role = "Руководитель" if is_admin(m.from_user.id) else f"Бригада: {teams}"
    await m.answer(f"Здравствуйте, {u['name']}!\n{role}", reply_markup=menu(m.from_user.id))


@router.message(Command("cancel"))
@router.message(F.text == BTN_CANCEL)
async def cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Отменено", reply_markup=menu(m.from_user.id))


# ---------- добавление расхода ----------
@router.message(F.text == BTN_ADD)
async def add_start(m: Message, state: FSMContext):
    await state.clear()
    u = me(m.from_user)
    if not has_access(u, m.from_user.id):
        return await m.answer("Нет доступа.")
    objs = (db.list_objects(active_only=True) if is_admin(m.from_user.id)
            else db.objects_for_user(u["id"]))
    if not objs:
        return await m.answer("Нет активных объектов.")
    rows = [[IB(text=obj_title(o)[:60], callback_data=f"ae:{o['id']}")] for o in objs[:60]]
    await m.answer("На какой объект расход?", reply_markup=kb(rows))


@router.callback_query(F.data.startswith("ae:"))
async def add_pick_obj(c: CallbackQuery, state: FSMContext):
    oid = int(c.data[3:])
    u, obj = me(c.from_user), db.get_object(oid)
    if not can_see_object(u, c.from_user.id, obj) or obj["status"] == "closed":
        return await c.answer("Нет доступа к объекту", show_alert=True)
    roles = db.user_roles_on_object(u["id"], obj)
    team_id = None if is_admin(c.from_user.id) else next(iter(roles.values()))
    await state.set_state(AddExp.amount)
    await state.update_data(object_id=oid, team_id=team_id)
    await c.message.answer(f"{obj_title(obj)}\n\nВведите сумму расхода (только число):",
                           reply_markup=CANCEL_KB)
    await c.answer()


@router.message(AddExp.amount)
async def add_amount(m: Message, state: FSMContext):
    amount = parse_amount(m.text)
    if not amount:
        return await m.answer("Не понял сумму. Пример: 150000")
    await state.update_data(amount=amount)
    await state.set_state(AddExp.category)
    rows = [[IB(text=cat, callback_data=f"cat:{i}")] for i, cat in enumerate(db.CATEGORIES)]
    await m.answer(f"Сумма: {money(amount)}\nВыберите категорию:", reply_markup=kb(rows))


@router.callback_query(AddExp.category, F.data.startswith("cat:"))
async def add_category(c: CallbackQuery, state: FSMContext):
    await state.update_data(category=db.CATEGORIES[int(c.data[4:])])
    await state.set_state(AddExp.comment)
    await c.message.answer("Напишите комментарий (что купили / за что):",
                           reply_markup=kb([[IB(text="Без комментария", callback_data="nocomment")]]))
    await c.answer()


async def _save_expense(msg: Message, tg_user, state: FSMContext, bot: Bot, comment):
    d = await state.get_data()
    await state.clear()
    u = me(tg_user)
    eid = db.add_expense(d["object_id"], d["team_id"], u["id"], d["amount"], d["category"], comment)
    e = db.get_expense(eid)
    await msg.answer(f"✅ Расход сохранён\n{expense_line(e)}",
                     reply_markup=menu(tg_user.id))
    await msg.answer("Если ошиблись:", reply_markup=kb([[IB(text="✏️ Изменить", callback_data=f"ee:{eid}")]]))
    if NOTIFY_EXPENSES and not is_admin(tg_user.id):
        await notify_admins(bot, f"💸 Новый расход от {u['name']} ({e['team_name'] or ''})\n{expense_line(e)}")


@router.message(AddExp.comment)
async def add_comment(m: Message, state: FSMContext, bot: Bot):
    await _save_expense(m, m.from_user, state, bot, (m.text or "").strip())


@router.callback_query(AddExp.comment, F.data == "nocomment")
async def add_nocomment(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await _save_expense(c.message, c.from_user, state, bot, "")


def expense_line(e):
    edited = " (изм.)" if e["updated_at"] and e["updated_at"] != e["created_at"] else ""
    return (f"#{e['id']} · {e['created_at']}{edited}\n🏗 #{e['object_id']} {e['client_name'] or ''}\n"
            f"💵 {money(e['amount'])} · {e['category'] or ''}\n"
            + (f"📝 {e['comment']}\n" if e["comment"] else "")
            + f"👤 {e['user_name'] or 'Руководитель'}")


# ---------- мои расходы и редактирование ----------
@router.message(F.text == BTN_EXP)
async def my_expenses(m: Message, state: FSMContext):
    await state.clear()
    u = me(m.from_user)
    if not has_access(u, m.from_user.id):
        return await m.answer("Нет доступа.")
    items = db.expenses_for_user(u["id"], 20)
    if not items:
        return await m.answer("Расходов пока нет.")
    total = sum(e["amount"] for e in items)
    await m.answer(f"Последние расходы ({len(items)}), сумма: {money(total)}")
    for e in items:
        markup = None
        if e["user_id"] == u["id"] and (e["object_status"] != "closed" or is_admin(m.from_user.id)):
            markup = kb([[IB(text="✏️ Изменить", callback_data=f"ee:{e['id']}")]])
        await m.answer(expense_line(e), reply_markup=markup)


def can_edit(u, tg_id, e):
    if not e:
        return False
    if is_admin(tg_id):
        return True
    return e["user_id"] == u["id"] and e["object_status"] != "closed"


@router.callback_query(F.data.startswith("ee:"))
async def edit_menu(c: CallbackQuery, state: FSMContext):
    eid = int(c.data[3:])
    u, e = me(c.from_user), db.get_expense(eid)
    if not can_edit(u, c.from_user.id, e):
        return await c.answer("Изменить нельзя", show_alert=True)
    await state.clear()
    await c.message.answer(expense_line(e), reply_markup=kb([
        [IB(text="💵 Сумма", callback_data=f"es:{eid}"), IB(text="📝 Комментарий", callback_data=f"ec:{eid}")],
        [IB(text="🏷 Категория", callback_data=f"ek:{eid}"), IB(text="🗑 Удалить", callback_data=f"xd:{eid}")],
    ]))
    await c.answer()


@router.callback_query(F.data.startswith(("es:", "ec:")))
async def edit_field(c: CallbackQuery, state: FSMContext):
    eid = int(c.data[3:])
    if not can_edit(me(c.from_user), c.from_user.id, db.get_expense(eid)):
        return await c.answer("Изменить нельзя", show_alert=True)
    await state.update_data(eid=eid)
    if c.data.startswith("es:"):
        await state.set_state(EditExp.amount)
        await c.message.answer("Новая сумма:", reply_markup=CANCEL_KB)
    else:
        await state.set_state(EditExp.comment)
        await c.message.answer("Новый комментарий:", reply_markup=CANCEL_KB)
    await c.answer()


@router.message(EditExp.amount)
async def edit_amount(m: Message, state: FSMContext):
    amount = parse_amount(m.text)
    if not amount:
        return await m.answer("Не понял сумму. Пример: 150000")
    eid = (await state.get_data())["eid"]
    await state.clear()
    db.update_expense(eid, amount=amount)
    await m.answer("✅ Сумма изменена\n" + expense_line(db.get_expense(eid)), reply_markup=menu(m.from_user.id))


@router.message(EditExp.comment)
async def edit_comment(m: Message, state: FSMContext):
    eid = (await state.get_data())["eid"]
    await state.clear()
    db.update_expense(eid, comment=(m.text or "").strip())
    await m.answer("✅ Комментарий изменён\n" + expense_line(db.get_expense(eid)),
                   reply_markup=menu(m.from_user.id))


@router.callback_query(F.data.startswith("ek:"))
async def edit_cat_menu(c: CallbackQuery):
    eid = int(c.data[3:])
    rows = [[IB(text=cat, callback_data=f"eks:{eid}:{i}")] for i, cat in enumerate(db.CATEGORIES)]
    await c.message.answer("Новая категория:", reply_markup=kb(rows))
    await c.answer()


@router.callback_query(F.data.startswith("eks:"))
async def edit_cat(c: CallbackQuery):
    _, eid, i = c.data.split(":")
    if not can_edit(me(c.from_user), c.from_user.id, db.get_expense(int(eid))):
        return await c.answer("Изменить нельзя", show_alert=True)
    db.update_expense(int(eid), category=db.CATEGORIES[int(i)])
    await c.message.answer("✅ Категория изменена\n" + expense_line(db.get_expense(int(eid))))
    await c.answer()


@router.callback_query(F.data.startswith("xd:"))
async def del_ask(c: CallbackQuery):
    eid = int(c.data[3:])
    await c.message.answer(f"Удалить расход #{eid}?", reply_markup=kb([[
        IB(text="Да, удалить", callback_data=f"xdy:{eid}"), IB(text="Нет", callback_data="noop")]]))
    await c.answer()


@router.callback_query(F.data.startswith("xdy:"))
async def del_yes(c: CallbackQuery):
    eid = int(c.data[4:])
    if not can_edit(me(c.from_user), c.from_user.id, db.get_expense(eid)):
        return await c.answer("Удалить нельзя", show_alert=True)
    db.delete_expense(eid)
    await c.message.edit_text(f"🗑 Расход #{eid} удалён")
    await c.answer()


@router.callback_query(F.data == "noop")
async def noop(c: CallbackQuery):
    await c.message.delete()
    await c.answer("Отменено")


# ---------- объекты и этапы ----------
@router.message(F.text == BTN_OBJ)
async def my_objects(m: Message, state: FSMContext):
    await state.clear()
    u = me(m.from_user)
    admin = is_admin(m.from_user.id)
    if not has_access(u, m.from_user.id):
        return await m.answer("Нет доступа.")
    objs = db.list_objects(active_only=True) if admin else db.objects_for_user(u["id"])
    if not objs:
        return await m.answer("Активных объектов нет.")
    for o in objs[:25]:
        roles = db.user_roles_on_object(u["id"], o)
        text = (f"🏗 {obj_title(o)}\n📞 {o['phone'] or '-'}\n⚡ {o['kw'] or 0:g} кВт\n"
                f"Этап: {o['status_label']}" + (" · 🚚 отгружено" if o["shipped_at"] else ""))
        if admin:
            text += (f"\n\nДоговор: {money(o['price'])}\nОплачено: {money(o['paid'])}\n"
                     f"Долг клиента: {money(o['debt'])}\nРасходы: {money(o['spent'])}")
        else:
            text += f"\nРасходы вашей бригады: {money(db.team_spent_on_object(o['id'], list(roles.values())))}"
        rows = [[IB(text=ACTIONS[a][0], callback_data=f"do:{a}:{o['id']}")]
                for a in available_actions(o, roles, admin)]
        await m.answer(text, reply_markup=kb(rows) if rows else None)


@router.callback_query(F.data.startswith("do:"))
async def action_ask(c: CallbackQuery):
    _, act, oid = c.data.split(":")
    await c.message.answer(f"Подтвердите: {ACTIONS[act][0]} (объект #{oid})", reply_markup=kb([[
        IB(text="Подтверждаю", callback_data=f"ok:{act}:{oid}"), IB(text="Отмена", callback_data="noop")]]))
    await c.answer()


@router.callback_query(F.data.startswith("ok:"))
async def action_do(c: CallbackQuery, bot: Bot):
    _, act, oid = c.data.split(":")
    u, o = me(c.from_user), db.get_object(int(oid))
    admin = is_admin(c.from_user.id)
    roles = db.user_roles_on_object(u["id"], o) if o else {}
    if not o or act not in available_actions(o, roles, admin):
        return await c.answer("Действие уже недоступно", show_alert=True)
    result = await apply_action(bot, act, int(oid), actor=u["name"])
    await c.message.edit_text(f"✅ {result}")
    await c.answer()


# ---------- руководитель ----------
@router.message(F.text == BTN_SUM)
async def summary(m: Message, state: FSMContext):
    await state.clear()
    if not is_admin(m.from_user.id):
        return
    objs = db.list_objects()
    active = [o for o in objs if o["status"] != "closed"]
    t = db.totals(objs)
    by = {s: sum(1 for o in objs if o["status"] == s) for s in db.STATUSES}
    lines = [f"{db.STATUSES[s]}: {n}" for s, n in by.items()]
    await m.answer(
        "📊 Сводка\n" + "\n".join(lines) +
        f"\n\nВсего объектов: {len(objs)} (активных {len(active)}), {t['kw']:g} кВт"
        f"\nСумма договоров: {money(t['price'])}\nПолучено: {money(t['paid'])}"
        f"\nДолг клиентов: {money(t['debt'])}\nРасходы: {money(t['spent'])}"
        f"\nДоговоры − расходы: {money(t['profit'])}")


@router.message(F.text == BTN_DEBT)
async def debts(m: Message, state: FSMContext):
    await state.clear()
    if not is_admin(m.from_user.id):
        return
    objs = sorted([o for o in db.list_objects() if o["debt"] > 0], key=lambda o: -o["debt"])
    if not objs:
        return await m.answer("Долгов нет 👍")
    lines = [f"#{o['id']} {o['client_name']} ({o['phone'] or '-'}) — {money(o['debt'])}" for o in objs[:40]]
    await m.answer(f"💰 Должники ({len(objs)}), всего {money(sum(o['debt'] for o in objs))}\n\n"
                   + "\n".join(lines))
