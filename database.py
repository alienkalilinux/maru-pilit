import aiosqlite
import sqlite3
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

from config import DB_PATH, DEFAULT_MASTER_SCHEDULE, service_occupied_hours, LAST_BOOKING_HOUR


async def init_db() -> None:
    """Создаёт таблицы, если их ещё нет."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                phone TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                first_name TEXT,
                service TEXT NOT NULL,
                appointment_date TEXT NOT NULL,
                appointment_time TEXT NOT NULL,
                price INTEGER DEFAULT 0,
                status TEXT DEFAULT 'new',
                client_comment TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                google_sheets_row INTEGER,
                photo_file_id TEXT,
                is_promo INTEGER DEFAULT 0
            )
            """
        )
        # Добавляем колонку photo_file_id, если таблица уже существовала без неё
        try:
            await db.execute("ALTER TABLE orders ADD COLUMN photo_file_id TEXT")
        except Exception:
            pass  # колонка уже существует
        # Признак заказа по акции
        try:
            await db.execute("ALTER TABLE orders ADD COLUMN is_promo INTEGER DEFAULT 0")
        except Exception:
            pass  # колонка уже существует
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS blocked_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                reason TEXT,
                blocked_by INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS order_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                comment TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (order_id) REFERENCES orders(id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS order_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                sender_type TEXT NOT NULL,   -- 'client' или 'admin'
                sender_id INTEGER NOT NULL,
                message_text TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (order_id) REFERENCES orders(id)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS order_followups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                stage TEXT NOT NULL,          -- confirm | week_check | month_reminder
                due_at TEXT NOT NULL,         -- локальное время 'YYYY-MM-DD HH:MM:SS'
                status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | done | skipped
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(order_id, stage)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS nail_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',  -- pending | answered
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await db.commit()


# ------------------------------------------------------------------
# Пользователи
# ------------------------------------------------------------------

async def upsert_user(user_id: int, username: Optional[str], first_name: Optional[str]) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (user_id, username, first_name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name
            """,
            (user_id, username, first_name),
        )
        await db.commit()


async def get_user(user_id: int) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_user_id_by_username(username: str) -> Optional[int]:
    """Ищет user_id по username (без @)."""
    if not username:
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id FROM users WHERE LOWER(username) = LOWER(?) LIMIT 1",
            (username.lstrip("@"),),
        )
        row = await cur.fetchone()
        return row[0] if row else None


# ------------------------------------------------------------------
# Заблокированные пользователи
# ------------------------------------------------------------------

async def block_user(
    user_id: int,
    username: Optional[str],
    first_name: Optional[str],
    reason: Optional[str] = None,
    blocked_by: Optional[int] = None,
) -> None:
    """Блокирует пользователя (повторная блокировка обновляет данные)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO blocked_users (user_id, username, first_name, reason, blocked_by)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                reason = excluded.reason,
                blocked_by = excluded.blocked_by
            """,
            (user_id, username, first_name, reason, blocked_by),
        )
        await db.commit()


async def unblock_user(user_id: int) -> bool:
    """Разблокирует пользователя. Возвращает True, если запись была."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM blocked_users WHERE user_id = ?", (user_id,))
        await db.commit()
        return cur.rowcount > 0


async def is_user_blocked(user_id: int) -> bool:
    if user_id is None:
        return False
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT 1 FROM blocked_users WHERE user_id = ?", (user_id,))
        return (await cur.fetchone()) is not None


async def get_blocked_user(user_id: int) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT * FROM blocked_users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_blocked_users() -> List[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT * FROM blocked_users ORDER BY created_at DESC")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def set_user_phone(user_id: int, phone: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET phone = ? WHERE user_id = ?", (phone, user_id))
        await db.commit()


# ------------------------------------------------------------------
# Заказы
# ------------------------------------------------------------------

async def add_order(
    user_id: int,
    username: Optional[str],
    first_name: Optional[str],
    service: str,
    appointment_date: str,
    appointment_time: str,
    price: int,
    client_comment: Optional[str] = None,
    photo_file_id: Optional[str] = None,
    is_promo: int = 0,
    status: str = "new",
) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            INSERT INTO orders
                (user_id, username, first_name, service, appointment_date,
                 appointment_time, price, client_comment, photo_file_id, is_promo, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, username, first_name, service, appointment_date,
             appointment_time, price, client_comment, photo_file_id, is_promo, status),
        )
        await db.commit()
        return cur.lastrowid


async def cancel_order(order_id: int, user_id: int) -> bool:
    """Удаляет заказ из базы данных. Возвращает True если заказ был удалён."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id FROM orders WHERE id = ? AND user_id = ?",
            (order_id, user_id),
        )
        row = await cur.fetchone()
        if not row:
            return False
        await db.execute("DELETE FROM order_comments WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM order_messages WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM order_followups WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM nail_feedback WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM orders WHERE id = ? AND user_id = ?", (order_id, user_id))
        await db.commit()
        return True


async def set_google_sheets_row(order_id: int, row: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE orders SET google_sheets_row = ? WHERE id = ?", (row, order_id))
        await db.commit()


async def get_google_sheets_row(order_id: int) -> Optional[int]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT google_sheets_row FROM orders WHERE id = ?", (order_id,))
        row = await cur.fetchone()
        return row[0] if row and row[0] else None


async def get_order(order_id: int) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT o.*, u.phone AS client_phone
            FROM orders o
            LEFT JOIN users u ON u.user_id = o.user_id
            WHERE o.id = ?
            """,
            (order_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def get_order_by_slot(appointment_date: str, appointment_time: str) -> Optional[Dict[str, Any]]:
    """Находит заказ по дате и времени (слот уникален)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            "SELECT * FROM orders WHERE appointment_date = ? AND appointment_time = ?",
            (appointment_date, appointment_time),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def count_orders() -> int:
    return await get_orders_count()


async def get_all_orders() -> List[Dict[str, Any]]:
    """Все заказы (без пагинации) — для автоочистки прошедших записей."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT * FROM orders")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def delete_order_by_id(order_id: int) -> None:
    """Полностью удаляет заказ и связанные комментарии/сообщения чата."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM order_comments WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM order_messages WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM order_followups WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM nail_feedback WHERE order_id = ?", (order_id,))
        await db.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        await db.commit()


async def get_orders(limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM orders
            ORDER BY appointment_date, appointment_time
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_orders_count() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM orders")
        row = await cur.fetchone()
        return row[0]


async def has_active_orders(user_id: int) -> bool:
    """Есть ли у клиента незавершённые записи (для показа пункта «Мои записи»)."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT 1 FROM orders WHERE user_id = ? AND status != 'done' LIMIT 1",
            (user_id,),
        )
        return (await cur.fetchone()) is not None


# ------------------------------------------------------------------
# Активные заказы и история завершённых
# ------------------------------------------------------------------

async def get_active_orders(limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
    """Текущие заказы (всё, кроме ушедших в историю)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM orders
            WHERE status != 'done'
            ORDER BY appointment_date, appointment_time
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_active_orders_count() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM orders WHERE status != 'done'")
        row = await cur.fetchone()
        return row[0]


async def get_completed_orders(limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
    """История: завершённые заказы, сначала свежие."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM orders
            WHERE status = 'done'
            ORDER BY appointment_date DESC, appointment_time DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_completed_orders_count() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM orders WHERE status = 'done'")
        row = await cur.fetchone()
        return row[0]


async def get_all_completed_orders() -> List[Dict[str, Any]]:
    """Все завершённые заказы (для сохранения истории в таблицу)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM orders
            WHERE status = 'done'
            ORDER BY appointment_date, appointment_time
            """
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def update_order_status(order_id: int, status: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))
        await db.commit()


async def set_order_user_id(order_id: int, user_id: int) -> None:
    """Восстанавливает Telegram ID клиента (после сброса SQLite он теряется)."""
    if not user_id:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE orders SET user_id = ? WHERE id = ?", (user_id, order_id))
        await db.commit()


async def set_google_sheets_row(order_id: int, row: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE orders SET google_sheets_row = ? WHERE id = ?", (row, order_id))
        await db.commit()


# ------------------------------------------------------------------
# Комментарии к заказу
# ------------------------------------------------------------------

async def add_order_comment(order_id: int, admin_id: int, comment: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO order_comments (order_id, admin_id, comment) VALUES (?, ?, ?)",
            (order_id, admin_id, comment),
        )
        await db.commit()


async def get_order_comments(order_id: int) -> List[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT oc.*, u.first_name, u.username
            FROM order_comments oc
            LEFT JOIN users u ON oc.admin_id = u.user_id
            WHERE oc.order_id = ?
            ORDER BY oc.created_at
            """,
            (order_id,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------
# Сообщения чата по заказу
# ------------------------------------------------------------------

async def add_order_message(order_id: int, sender_type: str, sender_id: int, message_text: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO order_messages (order_id, sender_type, sender_id, message_text)
            VALUES (?, ?, ?, ?)
            """,
            (order_id, sender_type, sender_id, message_text),
        )
        await db.commit()


async def get_order_messages(order_id: int) -> List[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT om.*, u.first_name, u.username
            FROM order_messages om
            LEFT JOIN users u ON om.sender_id = u.user_id
            WHERE om.order_id = ?
            ORDER BY om.created_at
            """,
            (order_id,),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


# --- Новые таблицы: расписание мастера и блокировки ---

async def init_master_schedule() -> None:
    """Создаёт таблицы для расписания мастера и блокировок."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS master_schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day_of_week INTEGER NOT NULL,  -- 0=Пн, 6=Вс
                start_hour INTEGER NOT NULL DEFAULT 10,
                end_hour INTEGER NOT NULL DEFAULT 20,
                is_working INTEGER NOT NULL DEFAULT 1,
                UNIQUE(day_of_week)
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS blocked_slots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                appointment_date TEXT NOT NULL,
                appointment_time TEXT NOT NULL,
                reason TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(appointment_date, appointment_time)
            )
            """
        )
        # Заполняем расписание по умолчанию из config
        for dow, info in DEFAULT_MASTER_SCHEDULE.items():
            await db.execute(
                """
                INSERT OR IGNORE INTO master_schedule (day_of_week, start_hour, end_hour, is_working)
                VALUES (?, ?, ?, ?)
                """,
                (dow, info["start_hour"], info["end_hour"], 1 if info["is_working"] else 0),
            )
        await db.commit()


async def get_master_schedule() -> List[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT * FROM master_schedule ORDER BY day_of_week")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def update_master_schedule(day_of_week: int, start_hour: int, end_hour: int, is_working: bool) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE master_schedule
            SET start_hour = ?, end_hour = ?, is_working = ?
            WHERE day_of_week = ?
            """,
            (start_hour, end_hour, 1 if is_working else 0, day_of_week),
        )
        await db.commit()


async def get_blocked_slots() -> List[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT * FROM blocked_slots ORDER BY appointment_date, appointment_time")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def add_blocked_slot(appointment_date: str, appointment_time: str, reason: Optional[str] = None) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT OR IGNORE INTO blocked_slots (appointment_date, appointment_time, reason)
            VALUES (?, ?, ?)
            """,
            (appointment_date, appointment_time, reason),
        )
        await db.commit()


async def remove_blocked_slot(appointment_date: str, appointment_time: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            DELETE FROM blocked_slots
            WHERE appointment_date = ? AND appointment_time = ?
            """,
            (appointment_date, appointment_time),
        )
        await db.commit()


async def block_whole_day(appointment_date: str, reason: Optional[str] = None) -> None:
    """Блокирует весь день (все часы с start_hour до end_hour из расписания)."""
    async with aiosqlite.connect(DB_PATH) as db:
        day_dt = datetime.strptime(appointment_date, "%Y-%m-%d")
        dow = day_dt.weekday()
        db.row_factory = sqlite3.Row
        cur = await db.execute("SELECT start_hour, end_hour FROM master_schedule WHERE day_of_week = ?", (dow,))
        row = await cur.fetchone()
        start_h = row["start_hour"] if row else 10
        end_h = row["end_hour"] if row else 20
        # end_h — последний доступный час начала записи (включительно),
        # поэтому блокируем и его, иначе 20:00 остаётся свободным.
        for hour in range(start_h, min(end_h, LAST_BOOKING_HOUR) + 1):
            t = f"{hour:02d}:00"
            await db.execute(
                """
                INSERT OR IGNORE INTO blocked_slots (appointment_date, appointment_time, reason)
                VALUES (?, ?, ?)
                """,
                (appointment_date, t, reason),
            )
        await db.commit()


async def get_busy_slots() -> List[Dict[str, Any]]:
    """Занятые часы из заказов (не отменённых).

    Запись блокирует не только своё время начала, но и все часы, пока
    длится процедура, плюс час перерыва после неё.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT appointment_date, appointment_time, service
            FROM orders
            WHERE status != 'cancelled'
            """
        )
        rows = await cur.fetchall()

    busy: List[Dict[str, Any]] = []
    for row in rows:
        try:
            start = datetime.strptime(
                f"{row['appointment_date']} {row['appointment_time']}",
                "%Y-%m-%d %H:%M",
            )
        except (ValueError, TypeError):
            continue
        occupied = service_occupied_hours(row["service"] or "")
        for i in range(occupied):
            slot = start + timedelta(hours=i)
            # Запись не тянется на следующий день
            if slot.date() != start.date():
                break
            busy.append({
                "appointment_date": slot.strftime("%Y-%m-%d"),
                "appointment_time": slot.strftime("%H:%M"),
            })
    return busy


# ------------------------------------------------------------------
# Напоминания после записи (подтверждение визита, состояние ногтей, обновление)
# ------------------------------------------------------------------

def _fmt_dt(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


async def add_followup(order_id: int, stage: str, due_at: datetime,
                       status: str = "pending") -> None:
    """Создаёт отложенное действие для заказа (повторный вызов обновляет время и статус)."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO order_followups (order_id, stage, due_at, status)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(order_id, stage) DO UPDATE SET
                due_at = excluded.due_at,
                status = excluded.status
            """,
            (order_id, stage, _fmt_dt(due_at), status),
        )
        await db.commit()


async def get_followups_with_slots() -> List[Dict[str, Any]]:
    """Все напоминания вместе с датой/временем записи (для сохранения в таблицу)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT f.order_id, f.stage, f.due_at, f.status,
                   o.appointment_date, o.appointment_time, o.user_id
            FROM order_followups f
            JOIN orders o ON o.id = f.order_id
            ORDER BY o.appointment_date, o.appointment_time, f.stage
            """
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_due_followups(now: datetime) -> List[Dict[str, Any]]:
    """Действия, которые уже пора выполнить."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM order_followups
            WHERE status = 'pending' AND due_at <= ?
            ORDER BY due_at
            """,
            (_fmt_dt(now),),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_followup(order_id: int, stage: str) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            "SELECT * FROM order_followups WHERE order_id = ? AND stage = ?",
            (order_id, stage),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def set_followup_status(order_id: int, stage: str, status: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE order_followups SET status = ? WHERE order_id = ? AND stage = ?",
            (status, order_id, stage),
        )
        await db.commit()


async def has_open_followups(order_id: int) -> bool:
    """Есть ли у заказа ещё не выполненные отложенные действия."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT 1 FROM order_followups
            WHERE order_id = ? AND status IN ('pending', 'sent')
            LIMIT 1
            """,
            (order_id,),
        )
        return (await cur.fetchone()) is not None


async def get_sent_confirm_older_than(cutoff: datetime) -> List[Dict[str, Any]]:
    """Подтверждения визита, которые админ так и не нажал."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM order_followups
            WHERE stage = 'confirm' AND status = 'sent' AND due_at <= ?
            """,
            (_fmt_dt(cutoff),),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def add_nail_feedback(order_id: int, user_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO nail_feedback (order_id, user_id) VALUES (?, ?)",
            (order_id, user_id),
        )
        await db.commit()


async def get_pending_nail_feedback(user_id: int) -> Optional[Dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = await db.execute(
            """
            SELECT * FROM nail_feedback
            WHERE user_id = ? AND status = 'pending'
            ORDER BY id DESC LIMIT 1
            """,
            (user_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None


async def mark_nail_feedback_answered(feedback_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE nail_feedback SET status = 'answered' WHERE id = ?",
            (feedback_id,),
        )
        await db.commit()


# --- Синхронные обёртки (если понадобятся вне async контекста) ---

def get_order_sync(order_id: int) -> Optional[Dict[str, Any]]:
    with sqlite3.connect(DB_PATH) as db:
        db.row_factory = sqlite3.Row
        cur = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,))
        row = cur.fetchone()
        return dict(row) if row else None