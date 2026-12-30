"""База данных (SQLite). Один файл solar.db — бэкапьте его."""
import os
import secrets
import sqlite3

import rates
from datetime import datetime
from zoneinfo import ZoneInfo

DB_PATH = os.getenv("DB_PATH", "solar.db")
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Tashkent"))

KINDS = {"welding": "Сварщики", "electric": "Электромонтаж", "supply": "Снабжение"}
STATUSES = {
    "welding": "Сварка",
    "electric": "Электромонтаж",
    "ready": "Готов к сдаче",
    "closed": "Сдан",
}
CATEGORIES = ["Материалы", "Расходники", "Транспорт", "Оплата работы", "Инструмент", "Прочее"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, tg_id INTEGER UNIQUE NOT NULL, name TEXT, username TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS teams(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
  invite_code TEXT UNIQUE, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS team_members(
  team_id INTEGER REFERENCES teams(id), user_id INTEGER REFERENCES users(id),
  PRIMARY KEY(team_id, user_id));
CREATE TABLE IF NOT EXISTS objects(
  id INTEGER PRIMARY KEY, client_name TEXT, phone TEXT, address TEXT,
  kw REAL DEFAULT 0, price REAL DEFAULT 0, status TEXT DEFAULT 'welding', note TEXT,
  welding_team_id INTEGER, electric_team_id INTEGER, supply_team_id INTEGER,
  created_at TEXT, shipped_at TEXT, welding_done_at TEXT, electric_done_at TEXT, closed_at TEXT);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, object_id INTEGER REFERENCES objects(id) ON DELETE CASCADE,
  amount REAL NOT NULL, note TEXT, paid_at TEXT);
CREATE TABLE IF NOT EXISTS expenses(
  id INTEGER PRIMARY KEY, object_id INTEGER REFERENCES objects(id) ON DELETE CASCADE,
  team_id INTEGER, user_id INTEGER, amount REAL NOT NULL, category TEXT, comment TEXT,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS shipments(
  id INTEGER PRIMARY KEY, object_id INTEGER REFERENCES objects(id) ON DELETE CASCADE,
  qty INTEGER NOT NULL, comment TEXT, user_id INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, unit TEXT DEFAULT 'шт', min_qty REAL DEFAULT 0,
  is_panel INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS stock_moves(
  id INTEGER PRIMARY KEY, item_id INTEGER REFERENCES items(id), qty REAL NOT NULL,
  kind TEXT NOT NULL, object_id INTEGER REFERENCES objects(id) ON DELETE SET NULL,
  price REAL, currency TEXT, rate REAL, unit_cost_uzs REAL, user_id INTEGER, comment TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_moves_item ON stock_moves(item_id);
CREATE INDEX IF NOT EXISTS ix_moves_obj ON stock_moves(object_id);
CREATE INDEX IF NOT EXISTS ix_exp_obj ON expenses(object_id);
CREATE INDEX IF NOT EXISTS ix_pay_obj ON payments(object_id);
"""


def now() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")


def _conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def q(sql, p=()):
    c = _conn()
    try:
        return [dict(r) for r in c.execute(sql, p).fetchall()]
    finally:
        c.close()


def q1(sql, p=()):
    r = q(sql, p)
    return r[0] if r else None


def ex(sql, p=()):
    c = _conn()
    try:
        cur = c.execute(sql, p)
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


def init():
    c = _conn()
    c.executescript(SCHEMA)
    # миграции: новые колонки добавляются к старой базе, данные сохраняются
    for sql in ["ALTER TABLE users ADD COLUMN lang TEXT",
                "ALTER TABLE objects ADD COLUMN currency TEXT DEFAULT 'UZS'",
                "ALTER TABLE objects ADD COLUMN lat REAL",
                "ALTER TABLE objects ADD COLUMN lon REAL",
                "ALTER TABLE payments ADD COLUMN currency TEXT DEFAULT 'UZS'",
                "ALTER TABLE payments ADD COLUMN rate REAL"]:
        try:
            c.execute(sql)
        except sqlite3.OperationalError:
            pass
    c.execute("UPDATE objects SET currency='UZS' WHERE currency IS NULL")
    c.execute("UPDATE payments SET currency='UZS' WHERE currency IS NULL")
    c.execute("UPDATE payments SET rate=? WHERE rate IS NULL", (rates.get(),))
    c.commit()
    c.close()


def set_lang(tg_id, lang):
    ex("UPDATE users SET lang=? WHERE tg_id=?", (lang, tg_id))


def user_lang(tg_id):
    r = q1("SELECT lang FROM users WHERE tg_id=?", (tg_id,))
    return (r or {}).get("lang") or "ru"


# ---------- пользователи и бригады ----------
def get_or_create_user(tg_id, name, username):
    u = q1("SELECT * FROM users WHERE tg_id=?", (tg_id,))
    if u:
        if u["name"] != name or u["username"] != username:
            ex("UPDATE users SET name=?, username=? WHERE id=?", (name, username, u["id"]))
            u.update(name=name, username=username)
        return u
    uid = ex("INSERT INTO users(tg_id,name,username,created_at) VALUES(?,?,?,?)",
             (tg_id, name, username, now()))
    return q1("SELECT * FROM users WHERE id=?", (uid,))


def all_users():
    return q("SELECT * FROM users ORDER BY name")


def list_teams(active=True, kind=None):
    sql = "SELECT * FROM teams WHERE 1=1"
    p = []
    if active:
        sql += " AND active=1"
    if kind:
        sql += " AND kind=?"
        p.append(kind)
    return q(sql + " ORDER BY kind, name", p)


def get_team(tid):
    return q1("SELECT * FROM teams WHERE id=?", (tid,))


def team_by_code(code):
    return q1("SELECT * FROM teams WHERE invite_code=? AND active=1", (code,))


def create_team(name, kind):
    return ex("INSERT INTO teams(name,kind,invite_code) VALUES(?,?,?)",
              (name, kind, secrets.token_urlsafe(6)))


def update_team(tid, name):
    ex("UPDATE teams SET name=? WHERE id=?", (name, tid))


def regen_code(tid):
    ex("UPDATE teams SET invite_code=? WHERE id=?", (secrets.token_urlsafe(6), tid))


def deactivate_team(tid):
    ex("UPDATE teams SET active=0, invite_code=NULL WHERE id=?", (tid,))
    ex("DELETE FROM team_members WHERE team_id=?", (tid,))


def add_member(tid, uid):
    ex("INSERT OR IGNORE INTO team_members(team_id,user_id) VALUES(?,?)", (tid, uid))


def remove_member(tid, uid):
    ex("DELETE FROM team_members WHERE team_id=? AND user_id=?", (tid, uid))


def team_members(tid):
    return q("SELECT u.* FROM users u JOIN team_members m ON m.user_id=u.id WHERE m.team_id=? "
             "ORDER BY u.name", (tid,))


def user_teams(uid):
    return q("SELECT t.* FROM teams t JOIN team_members m ON m.team_id=t.id "
             "WHERE m.user_id=? AND t.active=1", (uid,))


def team_tg_ids(tid):
    if not tid:
        return []
    return [r["tg_id"] for r in q(
        "SELECT u.tg_id FROM users u JOIN team_members m ON m.user_id=u.id WHERE m.team_id=?", (tid,))]


# ---------- объекты ----------
OBJ_SELECT = """
SELECT o.*,
  COALESCE((SELECT SUM(CASE WHEN p.currency=o.currency THEN p.amount
                             WHEN o.currency='USD' THEN p.amount / p.rate
                             ELSE p.amount * p.rate END)
            FROM payments p WHERE p.object_id=o.id),0) AS paid,
  COALESCE((SELECT SUM(amount) FROM expenses e WHERE e.object_id=o.id),0) AS spent,
  COALESCE((SELECT SUM(qty) FROM shipments s WHERE s.object_id=o.id),0)
  + COALESCE((SELECT -SUM(m.qty) FROM stock_moves m JOIN items i ON i.id=m.item_id
              WHERE m.object_id=o.id AND i.is_panel=1 AND m.kind IN ('out','return')),0) AS shipped_qty,
  COALESCE((SELECT -SUM(m.qty * COALESCE(m.unit_cost_uzs,0)) FROM stock_moves m
            WHERE m.object_id=o.id AND m.kind IN ('out','return')),0) AS materials,
  wt.name AS welding_team, et.name AS electric_team, st.name AS supply_team
FROM objects o
LEFT JOIN teams wt ON wt.id=o.welding_team_id
LEFT JOIN teams et ON et.id=o.electric_team_id
LEFT JOIN teams st ON st.id=o.supply_team_id
"""


def _finish(o):
    if o:
        cur = o.get("currency") or "UZS"
        o["currency"] = cur
        o["debt"] = (o["price"] or 0) - (o["paid"] or 0)                       # в валюте договора
        o["materials"] = o.get("materials") or 0                                 # материалы со склада, сум
        o["spent_cur"] = rates.convert(o["spent"] + o["materials"], "UZS", cur)  # расходы + материалы
        o["profit"] = (o["price"] or 0) - o["spent_cur"]                        # в валюте договора
        # для общих итогов всё в сумах по текущему курсу
        o["price_uzs"] = rates.to_uzs(o["price"], cur)
        o["paid_uzs"] = rates.to_uzs(o["paid"], cur)
        o["debt_uzs"] = rates.to_uzs(o["debt"], cur)
        o["status_label"] = STATUSES.get(o["status"], o["status"])
    return o


def get_object(oid):
    return _finish(q1(OBJ_SELECT + " WHERE o.id=?", (oid,)))


def list_objects(status=None, active_only=False, search=None):
    sql, p = OBJ_SELECT + " WHERE 1=1", []
    if status:
        sql += " AND o.status=?"
        p.append(status)
    if active_only:
        sql += " AND o.status!='closed'"
    if search:
        sql += " AND (o.client_name LIKE ? OR o.phone LIKE ? OR o.address LIKE ?)"
        p += [f"%{search}%"] * 3
    return [_finish(o) for o in q(sql + " ORDER BY o.id DESC", p)]


def objects_for_user(uid, active_only=True):
    sql = OBJ_SELECT + """ WHERE (o.welding_team_id IN (SELECT team_id FROM team_members WHERE user_id=:u)
        OR o.electric_team_id IN (SELECT team_id FROM team_members WHERE user_id=:u)
        OR o.supply_team_id IN (SELECT team_id FROM team_members WHERE user_id=:u))"""
    if active_only:
        sql += " AND o.status!='closed'"
    return [_finish(o) for o in q(sql + " ORDER BY o.id DESC", {"u": uid})]


def user_roles_on_object(uid, obj):
    """Какие роли (welding/electric/supply) у пользователя на объекте и team_id."""
    tids = {t["id"] for t in user_teams(uid)}
    roles = {}
    for kind in KINDS:
        tid = obj.get(f"{kind}_team_id")
        if tid and tid in tids:
            roles[kind] = tid
    return roles


OBJ_FIELDS = ["client_name", "phone", "address", "kw", "price", "currency", "lat", "lon", "note",
              "welding_team_id", "electric_team_id", "supply_team_id"]


def create_object(data):
    cols = OBJ_FIELDS + ["status", "created_at"]
    vals = [data.get(f) for f in OBJ_FIELDS] + ["welding", now()]
    return ex(f"INSERT INTO objects({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)


def update_object(oid, data):
    fields = [f for f in OBJ_FIELDS + ["status"] if f in data]
    ex(f"UPDATE objects SET {', '.join(f + '=?' for f in fields)} WHERE id=?",
       [data[f] for f in fields] + [oid])


def set_object(oid, **kw):
    ex(f"UPDATE objects SET {', '.join(k + '=?' for k in kw)} WHERE id=?", list(kw.values()) + [oid])


def delete_object(oid):
    ex("DELETE FROM objects WHERE id=?", (oid,))


# ---------- отгрузки панелей ----------
def add_shipment(oid, qty, comment, user_id=None):
    sid = ex("INSERT INTO shipments(object_id,qty,comment,user_id,created_at) VALUES(?,?,?,?,?)",
             (oid, qty, comment, user_id, now()))
    ex("UPDATE objects SET shipped_at=? WHERE id=? AND shipped_at IS NULL", (now(), oid))
    return sid


def shipments(oid):
    return q("SELECT s.*, u.name AS user_name FROM shipments s LEFT JOIN users u ON u.id=s.user_id "
             "WHERE s.object_id=? ORDER BY s.created_at", (oid,))


def delete_shipment(sid):
    s = q1("SELECT * FROM shipments WHERE id=?", (sid,))
    ex("DELETE FROM shipments WHERE id=?", (sid,))
    if s and not q1("SELECT 1 FROM shipments WHERE object_id=?", (s["object_id"],)):
        ex("UPDATE objects SET shipped_at=NULL WHERE id=?", (s["object_id"],))
    return s


# ---------- склад ----------
UNITS = ["шт", "м", "кг", "л", "компл"]


def create_item(name, unit="шт", min_qty=0, is_panel=None):
    if is_panel is None:  # «панель/panel» в названии — считаем как солнечные панели
        is_panel = 1 if any(w in name.lower() for w in ("панел", "panel")) else 0
    return ex("INSERT INTO items(name,unit,min_qty,is_panel) VALUES(?,?,?,?)",
              (name.strip(), unit if unit in UNITS else "шт", min_qty or 0, int(bool(is_panel))))


def update_item(iid, **kw):
    ex(f"UPDATE items SET {', '.join(k + '=?' for k in kw)} WHERE id=?", list(kw.values()) + [iid])


def get_item(iid):
    return q1(ITEMS_SELECT + " WHERE i.id=? GROUP BY i.id", (iid,))


ITEMS_SELECT = """
SELECT i.*, COALESCE(SUM(m.qty),0) AS balance,
  (SELECT SUM(m2.qty * m2.price * CASE WHEN m2.currency='USD' THEN m2.rate ELSE 1 END) / NULLIF(SUM(m2.qty),0)
     FROM stock_moves m2 WHERE m2.item_id=i.id AND m2.kind='in' AND m2.price>0) AS avg_cost
FROM items i LEFT JOIN stock_moves m ON m.item_id=i.id
"""


def list_items(active=True):
    rows = q(ITEMS_SELECT + (" WHERE i.active=1" if active else "") + " GROUP BY i.id ORDER BY i.name")
    for r in rows:
        r["low"] = r["min_qty"] and r["balance"] <= r["min_qty"]
    return rows


def add_move(item_id, qty, kind, object_id=None, price=None, currency=None, user_id=None, comment=""):
    """qty со знаком: приход +, отгрузка −, возврат +, корректировка ±.
    Для отгрузки/возврата запоминаем себестоимость единицы на момент операции."""
    unit_cost = None
    if kind in ("out", "return"):
        it = get_item(item_id)
        unit_cost = (it or {}).get("avg_cost") or 0
    mid = ex("INSERT INTO stock_moves(item_id,qty,kind,object_id,price,currency,rate,unit_cost_uzs,user_id,comment,created_at) "
             "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
             (item_id, qty, kind, object_id, price, currency, rates.get(), unit_cost, user_id, comment, now()))
    if kind == "out" and object_id:
        ex("UPDATE objects SET shipped_at=? WHERE id=? AND shipped_at IS NULL", (now(), object_id))
    return mid


MOVES_SELECT = """
SELECT m.*, i.name AS item_name, i.unit, u.name AS user_name, o.client_name
FROM stock_moves m JOIN items i ON i.id=m.item_id
LEFT JOIN users u ON u.id=m.user_id LEFT JOIN objects o ON o.id=m.object_id
"""


def list_moves(limit=100, item_id=None):
    if item_id:
        return q(MOVES_SELECT + " WHERE m.item_id=? ORDER BY m.id DESC LIMIT ?", (item_id, limit))
    return q(MOVES_SELECT + " ORDER BY m.id DESC LIMIT ?", (limit,))


def object_materials(oid):
    return q(MOVES_SELECT + " WHERE m.object_id=? AND m.kind IN ('out','return') ORDER BY m.id", (oid,))


def get_move(mid):
    return q1(MOVES_SELECT + " WHERE m.id=?", (mid,))


def delete_move(mid):
    m = get_move(mid)
    ex("DELETE FROM stock_moves WHERE id=?", (mid,))
    return m


# ---------- оплаты ----------
def add_payment(oid, amount, note, paid_at=None, currency="UZS"):
    return ex("INSERT INTO payments(object_id,amount,note,paid_at,currency,rate) VALUES(?,?,?,?,?,?)",
              (oid, amount, note, paid_at or now(), currency, rates.get()))


def payments(oid):
    return q("SELECT * FROM payments WHERE object_id=? ORDER BY paid_at", (oid,))


def delete_payment(pid):
    p = q1("SELECT * FROM payments WHERE id=?", (pid,))
    ex("DELETE FROM payments WHERE id=?", (pid,))
    return p


# ---------- расходы ----------
EXP_SELECT = """
SELECT e.*, t.name AS team_name, t.kind AS team_kind, u.name AS user_name,
       o.client_name, o.address, o.status AS object_status
FROM expenses e
LEFT JOIN teams t ON t.id=e.team_id
LEFT JOIN users u ON u.id=e.user_id
LEFT JOIN objects o ON o.id=e.object_id
"""


def add_expense(oid, team_id, user_id, amount, category, comment):
    t = now()
    return ex("INSERT INTO expenses(object_id,team_id,user_id,amount,category,comment,created_at,updated_at) "
              "VALUES(?,?,?,?,?,?,?,?)", (oid, team_id, user_id, amount, category, comment, t, t))


def get_expense(eid):
    return q1(EXP_SELECT + " WHERE e.id=?", (eid,))


def update_expense(eid, **kw):
    kw["updated_at"] = now()
    ex(f"UPDATE expenses SET {', '.join(k + '=?' for k in kw)} WHERE id=?", list(kw.values()) + [eid])


def delete_expense(eid):
    ex("DELETE FROM expenses WHERE id=?", (eid,))


def object_expenses(oid):
    return q(EXP_SELECT + " WHERE e.object_id=? ORDER BY e.created_at DESC", (oid,))


def expenses_for_user(uid, limit=20):
    """Свои расходы + расходы своих бригад."""
    return q(EXP_SELECT + """ WHERE e.user_id=? OR e.team_id IN
             (SELECT team_id FROM team_members WHERE user_id=?)
             ORDER BY e.created_at DESC LIMIT ?""", (uid, uid, limit))


def team_spent_on_object(oid, team_ids):
    if not team_ids:
        return 0
    ph = ",".join("?" * len(team_ids))
    r = q1(f"SELECT COALESCE(SUM(amount),0) s FROM expenses WHERE object_id=? AND team_id IN ({ph})",
           [oid, *team_ids])
    return r["s"]


def totals(objs):
    """Итоги в сумах (доллары пересчитаны по текущему курсу ЦБ)."""
    return {
        "price": sum(o["price_uzs"] for o in objs),
        "paid": sum(o["paid_uzs"] for o in objs),
        "debt": sum(max(o["debt_uzs"], 0) for o in objs),
        "spent": sum(o["spent"] for o in objs),
        "profit": sum(o["price_uzs"] - o["spent"] - o["materials"] for o in objs),
        "materials": sum(o["materials"] for o in objs),
        "kw": sum(o["kw"] or 0 for o in objs),
    }
