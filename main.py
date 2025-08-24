import asyncio
import json
import sqlite3
import uuid
import subprocess
from datetime import datetime, timedelta
from typing import Optional, List, Tuple
from functools import wraps

from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
)

# === НАСТРОЙКИ ===
BOT_TOKEN = "7900977069:AAGGHgnf9GPFqQjCVyffs9uCw1Cu4oySXiI"
ADMIN_ID = 1991552751  # твой Telegram ID

XRAY_CONFIG = "/usr/local/etc/xray/config.json"

# VLESS Reality
SERVER_ADDR = "185.58.115.221"
PORT = 443
SNI = "www.cloudflare.com"
PUBLIC_KEY = "GNligj6Ji9XELMMgOQFN-3-IBdDWJShDmY_44CpIeX0"  # pbk
SHORT_ID = "345945fbd4038bf2"                           # sid
FLOW = "xtls-rprx-vision"
TRANSPORT = "tcp"

SUPPORT_TEXT = "Поддержка: напиши сюда @your_support"
HOWTO_TEXT = (
    "Как подключиться:\n"
    "1) Установи клиент: v2rayNG (Android) / v2rayN (Windows) / Shadowrocket (iOS)\n"
    "2) Получи ссылку через 'Создать конфиг'\n"
    "3) Добавь её в приложение\n"
    "4) Включи подключение\n"
)

# === ИНИЦИАЛИЗАЦИЯ ===
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# === БАЗА ДАННЫХ ===
conn = sqlite3.connect("users.db")
cur = conn.cursor()

# users.approved: 0 (ожидает), 1 (одобрен), -1 (отклонён)
cur.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    approved INTEGER NOT NULL DEFAULT 0
)
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS configs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    uuid TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    is_trial INTEGER NOT NULL DEFAULT 0,
    created_by_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(user_id)
)
""")
conn.commit()

# === UI ===
def user_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Создать конфиг", callback_data="user_create")],
        [InlineKeyboardButton(text="🧪 Протестить VPN (3 дня)", callback_data="user_trial")],
        [InlineKeyboardButton(text="ℹ️ Как подключиться", callback_data="user_howto")],
        [InlineKeyboardButton(text="🆘 Поддержка", callback_data="user_support")]
    ])

def admin_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📜 Список подключений", callback_data="admin_list")],
        [InlineKeyboardButton(text="⏫ Продлить конфиг", callback_data="admin_extend")],
        [InlineKeyboardButton(text="🗑 Удалить конфиг", callback_data="admin_delete")],
        [InlineKeyboardButton(text="➕ Создать доп. конфиг", callback_data="admin_create_extra")]
    ])

def approval_kb(for_user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Одобрить", callback_data=f"approve_{for_user_id}")],
        [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"decline_{for_user_id}")]
    ])

# === XRAY HELPERS ===
def get_reality_inbound(config: dict):
    for inbound in config.get("inbounds", []):
        if inbound.get("protocol") == "vless":
            st = inbound.get("streamSettings", {})
            if st.get("security") == "reality":
                return inbound
    return None

def xray_restart():
    subprocess.run(["systemctl", "restart", "xray"])

def add_uuid_to_xray(user_uuid: str):
    with open(XRAY_CONFIG, "r") as f:
        cfg = json.load(f)
    inbound = get_reality_inbound(cfg)
    if not inbound:
        raise RuntimeError("Reality inbound не найден")
    clients = inbound.setdefault("settings", {}).setdefault("clients", [])
    if not any(c.get("id") == user_uuid for c in clients):
        clients.append({"id": user_uuid, "flow": FLOW})
    with open(XRAY_CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)
    xray_restart()

def remove_uuid_from_xray(user_uuid: str):
    with open(XRAY_CONFIG, "r") as f:
        cfg = json.load(f)
    inbound = get_reality_inbound(cfg)
    if not inbound:
        return
    clients = inbound.get("settings", {}).get("clients", [])
    inbound["settings"]["clients"] = [c for c in clients if c.get("id") != user_uuid]
    with open(XRAY_CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)
    xray_restart()

def build_vless_link(user_uuid: str) -> str:
    return (
        f"vless://{user_uuid}@{SERVER_ADDR}:{PORT}"
        f"?encryption=none&flow={FLOW}&security=reality"
        f"&sni={SNI}&fp=chrome&pbk={PUBLIC_KEY}&sid={SHORT_ID}"
        f"&type={TRANSPORT}#VPN"
    )

# === DB HELPERS ===
def ensure_user_row(user_id: int):
    cur.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (user_id,))
    conn.commit()

def set_approved(user_id: int, approved: int):
    cur.execute("INSERT OR REPLACE INTO users(user_id, approved) VALUES(?, ?)", (user_id, approved))
    conn.commit()

def is_approved(user_id: int) -> int:
    cur.execute("SELECT approved FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    return int(row[0]) if row else 0

def get_active_user_configs(user_id: int) -> List[Tuple]:
    now = datetime.now().isoformat()
    cur.execute("""SELECT id, uuid, expires_at, is_trial, created_by_admin, created_at
                   FROM configs WHERE user_id=? AND expires_at > ?""", (user_id, now))
    return cur.fetchall()

def create_config_record(user_id: int, user_uuid: str, days: int, is_trial=False, created_by_admin=False):
    expires_at = (datetime.now() + timedelta(days=days)).isoformat()
    cur.execute("""INSERT INTO configs(user_id, uuid, expires_at, is_trial, created_by_admin, created_at)
                   VALUES(?, ?, ?, ?, ?, ?)""",
                (user_id, user_uuid, expires_at, int(is_trial), int(created_by_admin), datetime.now().isoformat()))
    conn.commit()

def delete_config_record(config_id: int) -> Optional[str]:
    cur.execute("SELECT uuid FROM configs WHERE id=?", (config_id,))
    row = cur.fetchone()
    if not row: return None
    uuid_val = row[0]
    cur.execute("DELETE FROM configs WHERE id=?", (config_id,))
    conn.commit()
    return uuid_val

def extend_config_record(config_id: int, add_days: int) -> Optional[str]:
    cur.execute("SELECT expires_at FROM configs WHERE id=?", (config_id,))
    row = cur.fetchone()
    if not row: return None
    expires_at = row[0]
    new_exp = (datetime.fromisoformat(expires_at) + timedelta(days=add_days)).isoformat()
    cur.execute("UPDATE configs SET expires_at=? WHERE id=?", (new_exp, config_id))
    conn.commit()
    return new_exp

# === DECORATOR ===
def require_approved(func):
    @wraps(func)
    async def wrapper(cb: CallbackQuery, **data):
        if is_approved(cb.from_user.id) != 1:
            await cb.message.answer("⏳ Тебя ещё не одобрили. Подожди решения админа.")
            return
        return await func(cb)
    return wrapper

# === USER FLOW ===
@dp.message(F.text == "/start")
async def start_handler(message: Message):
    ensure_user_row(message.from_user.id)
    appr = is_approved(message.from_user.id)
    if appr == 1:
        await message.answer("Выбери действие:", reply_markup=user_menu())
        return
    elif appr == -1:
        await message.answer("❌ Админ отклонил доступ.")
        return
    # заявка админу
    uname = f"@{message.from_user.username}" if message.from_user.username else str(message.from_user.id)
    await bot.send_message(ADMIN_ID, f"🔔 Запрос от {uname}", reply_markup=approval_kb(message.from_user.id))
    await message.answer("⏳ Заявка отправлена админу. Жди одобрения.")

@dp.callback_query(F.data.startswith("approve_"))
async def approve_user(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID: return
    uid = int(cb.data.split("_")[1])
    set_approved(uid, 1)
    await cb.message.edit_text(f"✅ Пользователь {uid} одобрен")
    try:
        await bot.send_message(uid, "✅ Админ одобрил доступ. Открой меню:", reply_markup=user_menu())
    except: pass

@dp.callback_query(F.data.startswith("decline_"))
async def decline_user(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID: return
    uid = int(cb.data.split("_")[1])
    set_approved(uid, -1)
    await cb.message.edit_text(f"❌ Пользователь {uid} отклонён")
    try:
        await bot.send_message(uid, "❌ Админ отклонил заявку.")
    except: pass

# === USER CALLBACKS ===
@dp.callback_query(F.data == "user_support")
@require_approved
async def cb_user_support(cb: CallbackQuery):
    await cb.message.answer(SUPPORT_TEXT)

@dp.callback_query(F.data == "user_howto")
@require_approved
async def cb_user_howto(cb: CallbackQuery):
    await cb.message.answer(HOWTO_TEXT)

@dp.callback_query(F.data == "user_create")
@require_approved
async def cb_user_create(cb: CallbackQuery):
    uid = cb.from_user.id
    active = get_active_user_configs(uid)
    has_regular = any(row[3] == 0 for row in active)
    if has_regular and uid != ADMIN_ID:
        await cb.message.answer("У тебя уже есть активный конфиг.")
        return
    user_uuid = str(uuid.uuid4())
    try:
        add_uuid_to_xray(user_uuid)
        create_config_record(uid, user_uuid, 30, is_trial=False, created_by_admin=(uid == ADMIN_ID))
    except Exception as e:
        await cb.message.answer(f"Ошибка: {e}")
        return
    link = build_vless_link(user_uuid)
    await cb.message.answer(f"✅ Конфиг создан на 30 дней:\n<code>{link}</code>", parse_mode="HTML")

@dp.callback_query(F.data == "user_trial")
@require_approved
async def cb_user_trial(cb: CallbackQuery):
    uid = cb.from_user.id
    active = get_active_user_configs(uid)
    has_regular = any(row[3] == 0 for row in active)
    if has_regular:
        await cb.message.answer("Триал недоступен: у тебя уже есть конфиг.")
        return
    has_trial = any(row[3] == 1 for row in active)
    if has_trial:
        await cb.message.answer("У тебя уже есть активный тестовый доступ.")
        return
    user_uuid = str(uuid.uuid4())
    try:
        add_uuid_to_xray(user_uuid)
        create_config_record(uid, user_uuid, 3, is_trial=True)
    except Exception as e:
        await cb.message.answer(f"Ошибка: {e}")
        return
    link = build_vless_link(user_uuid)
    await cb.message.answer(f"🧪 Тестовый доступ (3 дня):\n<code>{link}</code>", parse_mode="HTML")

# === ADMIN PANEL ===
@dp.message(F.text == "/admin")
async def admin_handler(message: Message):
    if message.from_user.id != ADMIN_ID: return
    await message.answer("Админ-панель:", reply_markup=admin_menu())

@dp.callback_query(F.data == "admin_list")
async def cb_admin_list(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID: return
    cur.execute("SELECT id, user_id, uuid, expires_at, is_trial FROM configs ORDER BY id DESC LIMIT 20")
    rows = cur.fetchall()
    if not rows:
        await cb.message.answer("Подключений нет.")
        return
    now = datetime.now()
    lines = []
    for cid, uid, uuid_val, exp, is_trial in rows:
        status = "✅" if datetime.fromisoformat(exp) > now else "⌛"
        tag = "TRIAL" if is_trial else "REG"
        lines.append(f"#{cid} uid:{uid} {tag} до {exp} {status}")
    await cb.message.answer("\n".join(lines))

@dp.message(F.text.regexp(r"^/extend\s+\d+\s+\d+$"))
async def cmd_extend(message: Message):
    if message.from_user.id != ADMIN_ID: return
    _, cid, days = message.text.split()
    new_exp = extend_config_record(int(cid), int(days))
    if not new_exp:
        await message.answer("Не найден CONFIG_ID.")
    else:
        await message.answer(f"Продлено до {new_exp}")

@dp.message(F.text.regexp(r"^/del\s+\d+$"))
async def cmd_del(message: Message):
    if message.from_user.id != ADMIN_ID: return
    _, cid = message.text.split()
    uuid_val = delete_config_record(int(cid))
    if not uuid_val:
        await message.answer("Не найден CONFIG_ID.")
    else:
        remove_uuid_from_xray(uuid_val)
        await message.answer(f"Конфиг #{cid} удалён.")

@dp.message(F.text.regexp(r"^/create_extra\s+\d+\s+\d+$"))
async def cmd_create_extra(message: Message):
    if message.from_user.id != ADMIN_ID: return
    _, uid_s, days_s = message.text.split()
    uid, days = int(uid_s), int(days_s)
    user_uuid = str(uuid.uuid4())
    add_uuid_to_xray(user_uuid)
    create_config_record(uid, user_uuid, days, created_by_admin=True)
    link = build_vless_link(user_uuid)
    await message.answer(f"Доп. конфиг для {uid}:\n<code>{link}</code>", parse_mode="HTML")
    try:
        await bot.send_message(uid, f"Админ создал конфиг:\n<code>{link}</code>", parse_mode="HTML")
    except: pass

# === CRON ===
async def check_expired_loop():
    while True:
        now = datetime.now()
        cur.execute("SELECT id, user_id, uuid, expires_at FROM configs")
        for cid, uid, uuid_val, exp in cur.fetchall():
            if datetime.fromisoformat(exp) <= now:
                remove_uuid_from_xray(uuid_val)
                cur.execute("DELETE FROM configs WHERE id=?", (cid,))
                conn.commit()
                try:
                    await bot.send_message(uid, "⌛ Срок действия конфига истёк.")
                except: pass
        await asyncio.sleep(3600)

# === MAIN ===
async def main():
    asyncio.create_task(check_expired_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())