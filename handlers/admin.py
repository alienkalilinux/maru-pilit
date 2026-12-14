import logging
from datetime import datetime, timedelta

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery

from config import is_admin, GOOGLE_SHEETS_ID, LAST_BOOKING_HOUR, ADMIN_IDS
from database import (
    get_orders, get_orders_count, get_order, update_order_status,
    get_active_orders, get_active_orders_count,
    get_completed_orders, get_completed_orders_count,
    add_order_comment, get_order_comments, add_order_message,
    get_order_messages, upsert_user,
    init_master_schedule, get_master_schedule, update_master_schedule,
    get_blocked_slots, add_blocked_slot, remove_blocked_slot, block_whole_day,
    get_busy_slots, cancel_order,
    block_user, unblock_user, is_user_blocked, get_blocked_user, get_blocked_users,
    set_followup_status, get_followup,
)
from services.google_sheets import gs_service
from services.schedule_sheet import sync_schedule_sheet
from services.history import sync_history_sheet
from services.followups import schedule_after_visit, sync_followups_sheet
from services.notify import notify_admins
from keyboards.admin import (
    admin_main_menu, admin_orders_list_keyboard,
    admin_order_detail_keyboard, admin_status_keyboard,
    admin_schedule_menu, admin_block_menu,
    admin_worktime_menu, admin_block_days_keyboard,
    admin_block_times_keyboard,
    admin_blocked_dates_keyboard,
    admin_blocked_date_detail_keyboard,
    admin_delete_confirm_keyboard,
    admin_block_confirm_keyboard,
    admin_blocked_users_keyboard,
    admin_schedule_view_keyboard,
)
from keyboards.client import (
    generate_week_days, format_slot_label,
    WEEKDAYS_RU_SHORT, WEEKDAYS_RU_FULL, MONTHS_RU_SHORT,
)
from middlewares.admin_filter import IsAdminFilter
from utils import safe_edit, safe_edit_markup

router = Router()
log = logging.getLogger(__name__)

# ID чата с админом
ADMIN_CHAT_ID = None


class AdminChat(StatesGroup):
    awaiting_reply = State()


class AdminWorktime(StatesGroup):
    awaiting_day = State()
    awaiting_start = State()
    awaiting_end = State()


class AdminBlock(StatesGroup):
    awaiting_date = State()
    awaiting_time = State()
    awaiting_confirmation = State()


class AdminDeleteOrder(StatesGroup):
    awaiting_reason = State()


def _status_ru(status: str) -> str:
    return {"new": "Новый", "confirmed": "Подтверждён", "cancelled": "Отменён", "done": "Завершён"}.get(status, status)


# ------------------------------------------------------------------
# Вход в админ-панель
# ------------------------------------------------------------------

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    global ADMIN_CHAT_ID
    if not is_admin(message.from_user.id):
        return
    ADMIN_CHAT_ID = message.chat.id
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.first_name)
    sheets_url = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None
    await message.answer(
        "✦ Админ-панель мастера",
        reply_markup=admin_main_menu(sheets_url),
    )


@router.message(Command("testnotify"))
async def cmd_test_notify(message: Message):
    """Проверка доставки уведомлений: /testnotify в админ-аккаунте."""
    if not is_admin(message.from_user.id):
        return
    sent = await notify_admins(
        message.bot,
        "Проверка уведомлений: если ты видишь это сообщение, уведомления работают ✓",
    )
    await message.answer(
        f"Уведомление отправлено админам: {sent} из {len(ADMIN_IDS) or 1}"
    )


@router.callback_query(F.data == "admin:back")
async def cb_admin_back(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.clear()
    sheets_url = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None
    await safe_edit(callback.message, 
        "✦ Админ-панель мастера",
        reply_markup=admin_main_menu(sheets_url),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:schedule")
async def cb_admin_schedule(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await safe_edit(callback.message, 
        "✦ Расписание и блокировки:",
        reply_markup=admin_schedule_menu(),
    )
    await callback.answer()


def _schedule_hours(day_schedule: dict | None) -> set:
    """Множество рабочих часов дня (строки «ЧЧ:00») с учётом последнего слота."""
    if not day_schedule or not day_schedule.get("is_working", 1):
        return set()
    end = min(day_schedule["end_hour"], LAST_BOOKING_HOUR)
    return {f"{h:02d}:00" for h in range(day_schedule["start_hour"], end + 1)}


def _master_schedule_text(schedule: list, blocked: list) -> str:
    """Текст расписания мастера: рабочие часы по дням + будущие блокировки."""
    sched_by_dow = {s["day_of_week"]: s for s in schedule}

    lines = ["✦ РАСПИСАНИЕ МАСТЕРА", "", "РАБОЧИЕ ЧАСЫ"]
    for dow in range(7):
        s = sched_by_dow.get(dow)
        name = WEEKDAYS_RU_FULL[dow]
        if not s or not s.get("is_working", 1):
            lines.append(f"✕ {name}: выходной")
        else:
            end = min(s["end_hour"], LAST_BOOKING_HOUR)
            lines.append(f"✦ {name}: {s['start_hour']:02d}:00 — {end:02d}:00")

    today = datetime.now().date()
    horizon = today + timedelta(days=21)
    grouped: dict = {}
    for b in blocked:
        try:
            d = datetime.strptime(b["appointment_date"], "%Y-%m-%d").date()
        except (ValueError, KeyError):
            continue
        if d < today or d > horizon:
            continue
        grouped.setdefault(d, set()).add(b["appointment_time"])

    lines += ["", "ЗАБЛОКИРОВАНО (ближайшие 3 недели)"]
    if not grouped:
        lines.append("✦ Блокировок нет")
    else:
        for d in sorted(grouped):
            times = grouped[d]
            work = _schedule_hours(sched_by_dow.get(d.weekday()))
            label = "весь день" if (not work or work <= times) else ", ".join(sorted(times))
            lines.append(
                f"✦ {WEEKDAYS_RU_SHORT[d.weekday()]}, {d.day} {MONTHS_RU_SHORT[d.month]} — {label}"
            )
    return "\n".join(lines)


@router.callback_query(F.data == "admin:schedule_view")
async def cb_admin_schedule_view(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    await safe_edit(
        callback.message,
        _master_schedule_text(schedule, blocked),
        reply_markup=admin_schedule_view_keyboard(),
    )
    await callback.answer()


# ------------------------------------------------------------------
# Список заказов с пагинацией
# ------------------------------------------------------------------

PAGE_SIZE = 5


@router.callback_query(F.data == "admin:orders")
async def cb_admin_orders(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    total = await get_active_orders_count()
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    orders = await get_active_orders(limit=PAGE_SIZE, offset=0)
    await state.update_data(admin_orders_page=1)
    await safe_edit(callback.message, 
        f"✦ Все заказы (страница 1/{total_pages}, всего {total}):",
        reply_markup=admin_orders_list_keyboard(orders, 1, total_pages),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:orders_page:"))
async def cb_admin_orders_page(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    page = int(callback.data.split(":")[3])
    total = await get_active_orders_count()
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    offset = (page - 1) * PAGE_SIZE
    orders = await get_active_orders(limit=PAGE_SIZE, offset=offset)
    await state.update_data(admin_orders_page=page)
    await safe_edit(callback.message, 
        f"✦ Все заказы (страница {page}/{total_pages}, всего {total}):",
        reply_markup=admin_orders_list_keyboard(orders, page, total_pages),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:orders_done")
async def cb_admin_orders_done(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    total = await get_completed_orders_count()
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    orders = await get_completed_orders(limit=PAGE_SIZE, offset=0)
    await safe_edit(callback.message,
        f"✓ Завершённые заказы (страница 1/{total_pages}, всего {total}):\n"
        f"История хранится 30 дней.",
        reply_markup=admin_orders_list_keyboard(orders, 1, total_pages, mode="done"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:orders_done_page:"))
async def cb_admin_orders_done_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    page = int(callback.data.split(":")[3])
    total = await get_completed_orders_count()
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    offset = (page - 1) * PAGE_SIZE
    orders = await get_completed_orders(limit=PAGE_SIZE, offset=offset)
    await safe_edit(callback.message,
        f"✓ Завершённые заказы (страница {page}/{total_pages}, всего {total}):\n"
        f"История хранится 30 дней.",
        reply_markup=admin_orders_list_keyboard(orders, page, total_pages, mode="done"),
    )
    await callback.answer()


# ------------------------------------------------------------------
# Детали заказа
# ------------------------------------------------------------------

@router.callback_query(F.data.startswith("admin:order:"))
async def cb_admin_order_detail(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order:
        await callback.answer("Неизвестная команда", show_alert=True)
        return

    status_ru = _status_ru(order["status"])
    week = await get_followup(order_id, "week_check")
    month = await get_followup(order_id, "month_reminder")
    week_sent = bool(week and week.get("status") in ("sent", "done"))
    month_sent = bool(month and month.get("status") in ("sent", "done"))
    text = (
        f"Заказ #{order['id']}\n"
        f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
        f"Телефон: {order.get('client_phone') or '—'}\n"
        f"✦ Услуга: {order['service']}\n"
        f"✦ {order['appointment_date']} в {order['appointment_time']}\n"
        f"✦ Цена: {order['price']} ₽\n"
        f"Статус: {status_ru}\n"
        f"Напоминание через неделю: {'✓ отправлено' if week_sent else '✕ не отправлено'}\n"
        f"Напоминание через 3 недели: {'✓ отправлено' if month_sent else '✕ не отправлено'}\n"
    )
    if order.get("is_promo"):
        text = "🎁 ЗАКАЗ ПО АКЦИИ «МАНИКЮР-СЮРПРИЗ»\n\n" + text
    if order.get("client_comment"):
        text += f"\n✦ Пожелание клиента: {order['client_comment']}"
    if order.get("photo_file_id"):
        text += f"\n✦ Прикреплено фото клиента"

    comments = await get_order_comments(order_id)
    if comments:
        text += "\n\n✦ Комментарии админа:"
        for c in comments:
            text += f"\n✦ {c['created_at'][:16]} — {c['comment']}"

    blocked = await is_user_blocked(order["user_id"])
    await safe_edit(callback.message, text, reply_markup=admin_order_detail_keyboard(order_id, is_blocked=blocked))
    await callback.answer()


# ------------------------------------------------------------------
# Блокировка / разблокировка пользователей
# ------------------------------------------------------------------

async def _refresh_order_keyboard(order_id: int):
    """Клавиатура заказа с учётом статуса блокировки клиента."""
    order = await get_order(order_id)
    blocked = await is_user_blocked(order["user_id"]) if order else False
    return admin_order_detail_keyboard(order_id, is_blocked=blocked)


async def _sync_blocked_to_sheet():
    """Сохраняет актуальный список заблокированных в Google-таблицу (резервная копия)."""
    if gs_service._initialized:
        try:
            gs_service.sync_blocked_users(await get_blocked_users())
        except Exception as e:
            log.exception("Не удалось сохранить список блокировок в таблицу: %s", e)


@router.callback_query(F.data.startswith("admin:block_user:"))
async def cb_admin_block_user(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    if not order["user_id"]:
        await callback.answer(
            "У этого клиента нет Telegram ID (заказ восстановлен из таблицы) — блокировка недоступна.",
            show_alert=True,
        )
        return
    if is_admin(order["user_id"]):
        await callback.answer("Нельзя заблокировать администратора", show_alert=True)
        return

    await block_user(
        order["user_id"],
        order.get("username"),
        order.get("first_name"),
        reason=f"Блокировка из заказа #{order_id}",
        blocked_by=callback.from_user.id,
    )
    await _sync_blocked_to_sheet()

    # Уведомляем клиента
    try:
        await callback.bot.send_message(
            order["user_id"],
            "✕ Твой аккаунт заблокирован администратором.\n"
            "Ты больше не можешь создавать новые записи.\n"
            "Если это ошибка — напиши мастеру.",
        )
    except Exception as e:
        log.exception("Не удалось уведомить клиента о блокировке: %s", e)

    await safe_edit_markup(callback.message, 
        reply_markup=admin_order_detail_keyboard(order_id, is_blocked=True)
    )
    await callback.answer("Клиент заблокирован", show_alert=True)


@router.callback_query(F.data.startswith("admin:unblock_user:"))
async def cb_admin_unblock_user_from_order(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order or not order["user_id"]:
        await callback.answer("Заказ не найден", show_alert=True)
        return

    await unblock_user(order["user_id"])
    await _sync_blocked_to_sheet()

    try:
        await callback.bot.send_message(
            order["user_id"],
            "✦ Твой аккаунт разблокирован. Ты снова можешь создавать записи.",
        )
    except Exception as e:
        log.exception("Не удалось уведомить клиента о разблокировке: %s", e)

    await safe_edit_markup(callback.message, 
        reply_markup=admin_order_detail_keyboard(order_id, is_blocked=False)
    )
    await callback.answer("Клиент разблокирован", show_alert=True)


@router.callback_query(F.data == "admin:blocked_users")
async def cb_admin_blocked_users(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    users = await get_blocked_users()
    if not users:
        text = "✦ Заблокированные пользователи\n\nСписок пуст."
    else:
        lines = []
        for u in users:
            name = f"@{u['username']}" if u.get("username") else (u.get("first_name") or "—")
            lines.append(f"✦ {name} (ID {u['user_id']})")
        text = (
            f"✦ Заблокированные пользователи ({len(users)}):\n\n"
            + "\n".join(lines)
            + "\n\nНажмите на пользователя, чтобы разблокировать."
        )
    await safe_edit(callback.message, text, reply_markup=admin_blocked_users_keyboard(users))
    await callback.answer()


@router.callback_query(F.data.startswith("admin:unblock_user_id:"))
async def cb_admin_unblock_user_by_id(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    user_id = int(callback.data.split(":")[2])
    user = await get_blocked_user(user_id)
    await unblock_user(user_id)
    await _sync_blocked_to_sheet()

    try:
        await callback.bot.send_message(
            user_id,
            "✦ Твой аккаунт разблокирован. Ты снова можешь создавать записи.",
        )
    except Exception as e:
        log.exception("Не удалось уведомить клиента о разблокировке: %s", e)

    users = await get_blocked_users()
    if not users:
        text = "✦ Заблокированные пользователи\n\nСписок пуст."
    else:
        lines = []
        for u in users:
            name = f"@{u['username']}" if u.get("username") else (u.get("first_name") or "—")
            lines.append(f"✦ {name} (ID {u['user_id']})")
        text = (
            f"✦ Заблокированные пользователи ({len(users)}):\n\n"
            + "\n".join(lines)
            + "\n\nНажмите на пользователя, чтобы разблокировать."
        )
    await safe_edit(callback.message, text, reply_markup=admin_blocked_users_keyboard(users))
    name = f"@{user['username']}" if user and user.get("username") else "Пользователь"
    await callback.answer(f"{name} разблокирован", show_alert=True)


# ------------------------------------------------------------------
# Смена статуса
# ------------------------------------------------------------------

@router.callback_query(F.data.startswith("admin:setstatus:"))
async def cb_admin_set_status(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    _, _, order_id, new_status = callback.data.split(":")
    order_id = int(order_id)
    await update_order_status(order_id, new_status)
    await sync_schedule_sheet()
    await sync_history_sheet()
    order = await get_order(order_id)
    blocked = await is_user_blocked(order["user_id"]) if order else False
    await safe_edit_markup(callback.message, 
        reply_markup=admin_order_detail_keyboard(order_id, is_blocked=blocked)
    )
    await callback.answer(f"Статус изменён на {_status_ru(new_status)}")


# ------------------------------------------------------------------
# Подтверждение визита (кнопки под напоминанием после процедуры)
# ------------------------------------------------------------------

@router.callback_query(F.data.startswith("admin:visit_done:"))
async def cb_admin_visit_done(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order:
        await callback.answer("Заказ не найден", show_alert=True)
        return

    followup = await get_followup(order_id, "confirm")
    if followup and followup["status"] == "done":
        await callback.answer("Визит уже подтверждён ✓")
        return

    await set_followup_status(order_id, "confirm", "done")
    await sync_followups_sheet()
    await schedule_after_visit(order_id, order["appointment_date"], order["appointment_time"])
    if order["status"] != "cancelled":
        await update_order_status(order_id, "done")
        await sync_history_sheet()

    await safe_edit(
        callback.message,
        (callback.message.text or "") + "\n\n✓ Визит подтверждён",
        reply_markup=None,
    )
    await callback.answer("Визит подтверждён ✓")


@router.callback_query(F.data.startswith("admin:visit_missed:"))
async def cb_admin_visit_missed(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    followup = await get_followup(order_id, "confirm")
    if followup and followup["status"] == "done":
        await callback.answer("Визит уже подтверждён ✓")
        return
    await set_followup_status(order_id, "confirm", "skipped")
    await sync_followups_sheet()
    await safe_edit(
        callback.message,
        (callback.message.text or "") + "\n\n✕ Клиент не пришёл",
        reply_markup=None,
    )
    await callback.answer("Отмечено: клиент не пришёл")


# ------------------------------------------------------------------
# Комментарий админа к заказу
# ------------------------------------------------------------------

class AdminComment(StatesGroup):
    awaiting_comment = State()


@router.callback_query(F.data.startswith("admin:comment:"))
async def cb_admin_comment(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    await state.update_data(admin_comment_order_id=order_id)
    await state.set_state(AdminComment.awaiting_comment)
    await safe_edit(callback.message, "Введите комментарий к заказу:")
    await callback.answer()


@router.message(AdminComment.awaiting_comment)
async def msg_admin_comment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    order_id = data.get("admin_comment_order_id")
    comment = message.text.strip()
    if not comment:
        await message.answer("Комментарий не может быть пустым.")
        return
    await add_order_comment(order_id, message.from_user.id, comment)
    await state.clear()
    await message.answer("Комментарий добавлен.", reply_markup=await _refresh_order_keyboard(order_id))


# ------------------------------------------------------------------
# Чат с клиентом по заказу
# ------------------------------------------------------------------

@router.callback_query(F.data.startswith("admin:chat:"))
async def cb_admin_chat(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    await state.update_data(admin_chat_order_id=order_id)
    await state.set_state(AdminChat.awaiting_reply)

    order = await get_order(order_id)
    client_username = order["username"] or str(order["user_id"]) if order else "—"
    client_name = order["first_name"] or "—" if order else "—"

    messages = await get_order_messages(order_id)
    text = f"✦ Чат по заказу #{order_id}\n"
    text += f"✦ Клиент: {client_name} (@{client_username})\n\n"
    for m in messages[-10:]:
        sender = "Клиент" if m["sender_type"] == "client" else "Админ"
        text += f"[{m['created_at'][:16]}] {sender}: {m['message_text']}\n"
    text += "\nНапишите ответ клиенту. Для выхода используйте кнопку меню или /admin."

    await safe_edit(callback.message, text, reply_markup=await _refresh_order_keyboard(order_id))
    await callback.answer()


@router.message(AdminChat.awaiting_reply)
async def msg_admin_reply(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    order_id = data.get("admin_chat_order_id")
    if not order_id:
        await state.clear()
        return

    text = message.text.strip()
    if not text:
        return

    await add_order_message(order_id, "admin", message.from_user.id, text)

    order = await get_order(order_id)
    if order:
        try:
            await message.bot.send_message(
                order["user_id"],
                f"✦ Ответ мастера по заказу #{order_id}:\n{text}",
            )
        except Exception as e:
            log.exception("Не удалось отправить ответ клиенту: %s", e)
            await message.answer("Не удалось доставить сообщение клиенту.")
            return

    await message.answer("Ответ отправлен клиенту.", reply_markup=await _refresh_order_keyboard(order_id))
    await state.clear()


# ------------------------------------------------------------------
# Расписание мастера (админ)
# ------------------------------------------------------------------

@router.callback_query(F.data == "admin:schedule_master")
async def cb_admin_schedule_master(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    schedule = await get_master_schedule()
    text = "✦ Рабочее время мастера:\n\n"
    dow_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    for s in schedule:
        status = "✓ Работает" if s["is_working"] else "✕ Выходной"
        text += f"{dow_names[s['day_of_week']]}: {s['start_hour']:02d}:00 — {s['end_hour']:02d}:00 ({status})\n"
    text += "\nВыберите день для изменения:"
    await safe_edit(callback.message, text, reply_markup=admin_worktime_menu(schedule))
    await callback.answer()


@router.callback_query(F.data == "admin:settings")
async def cb_admin_settings(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    settings_text = (
        "✦ НАСТРОЙКИ МАСТЕРА\n\n"
        "✦ Расписание мастера — изменить рабочие часы по дням недели\n"
        "✕ Заблокированные слоты — закрыть даты/время для записи\n\n"
        "Используйте кнопку «✦ Расписание» в главном меню для изменений."
    )
    await safe_edit(callback.message, settings_text, reply_markup=admin_main_menu(
        f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None
    ))
    await callback.answer()


@router.callback_query(F.data.startswith("admin:worktime:"))
async def cb_admin_worktime(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    dow = int(callback.data.split(":")[2])
    await state.update_data(admin_worktime_dow=dow)
    await state.set_state(AdminWorktime.awaiting_start)
    await safe_edit(callback.message, 
        f"День недели: {dow}\n"
        f"Введите время начала работы (например, 10):"
    )
    await callback.answer()


@router.message(AdminWorktime.awaiting_start)
async def msg_admin_worktime_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        start_hour = int(message.text.strip())
        if start_hour < 0 or start_hour > 23:
            raise ValueError
    except ValueError:
        await message.answer("Введите корректный час (0-23).")
        return
    await state.update_data(admin_worktime_start=start_hour)
    await state.set_state(AdminWorktime.awaiting_end)
    await message.answer("Введите время конца работы (например, 20):")


@router.message(AdminWorktime.awaiting_end)
async def msg_admin_worktime_end(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        end_hour = int(message.text.strip())
        if end_hour < 0 or end_hour > 23:
            raise ValueError
    except ValueError:
        await message.answer("Введите корректный час (0-23).")
        return
    data = await state.get_data()
    dow = data["admin_worktime_dow"]
    start_hour = data["admin_worktime_start"]
    is_working = end_hour > start_hour
    await update_master_schedule(dow, start_hour, end_hour, is_working)
    await sync_schedule_sheet()
    await state.clear()
    await message.answer(
        f"Расписание обновлено: день {dow}, с {start_hour:02d}:00 до {end_hour:02d}:00, "
        f"{'рабочий' if is_working else 'выходной'}.",
        reply_markup=admin_main_menu(
            f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None
        ),
    )


# ------------------------------------------------------------------
# Блокировка слотов (админ)
# ------------------------------------------------------------------

def _pending_summary(pending: list) -> list:
    """Группирует список [date, time|None] в строки для сообщения."""
    grouped: dict = {}
    for p in pending:
        date_str, time_str = p[0], p[1]
        grouped.setdefault(date_str, [])
        if time_str and time_str not in grouped[date_str]:
            grouped[date_str].append(time_str)
    lines = []
    for date_str in sorted(grouped):
        times = grouped[date_str]
        if not times:
            lines.append(f"✦ {date_str} — весь день")
        else:
            lines.append(f"✦ {date_str} — {', '.join(sorted(times))}")
    return lines


def _fully_blocked_dates(days: list, schedule: list, blocked: list, pending: list) -> set:
    """Даты, на которых уже заблокированы все рабочие часы (в БД или в текущем выборе)."""
    schedule_by_dow = {s["day_of_week"]: s for s in schedule}
    blocked_by_date: dict = {}
    for b in blocked:
        blocked_by_date.setdefault(b["appointment_date"], set()).add(b["appointment_time"])

    result = set()
    for d in days:
        date_str = d["date"]
        dow = datetime.strptime(date_str, "%Y-%m-%d").weekday()
        sched = schedule_by_dow.get(dow)
        if not sched or not sched.get("is_working", 1):
            continue
        sched_times = {f"{h:02d}:00" for h in range(sched["start_hour"], min(sched["end_hour"], LAST_BOOKING_HOUR) + 1)}
        if not sched_times:
            continue
        pending_full = any(p[0] == date_str and p[1] is None for p in pending)
        pending_times = {p[1] for p in pending if p[0] == date_str and p[1]}
        if pending_full or sched_times <= (blocked_by_date.get(date_str, set()) | pending_times):
            result.add(date_str)
    return result


async def _render_day_selection(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    mode = data.get("block_mode", "day")
    offset = data.get("block_offset", 0)
    pending = data.get("pending_blocks", [])
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    days = generate_week_days(offset, schedule, blocked, busy)

    # Убираем дни, которые уже полностью заблокированы (повторно блокировать нечего)
    fully_blocked = _fully_blocked_dates(days, schedule, blocked, pending)
    days = [d for d in days if d["date"] not in fully_blocked]

    if mode == "day":
        title = "✕ Заблокировать день целиком"
    else:
        title = "✦ Заблокировать часы"
    text = f"{title}:\n\nВыберите день:"
    if not days:
        text += "\n\nНа этой неделе больше нет свободных дат для блокировки. Перейдите на другую неделю."
    if pending:
        text += f"\n\nВыбрано для блокировки: {len(pending)}"
    await safe_edit(callback.message, 
        text,
        reply_markup=admin_block_days_keyboard(
            days, mode, offset,
            pending_count=len(pending),
            has_prev=offset > 0,
            has_next=True,
        ),
    )


async def _day_available_slots(date_str: str, pending: list | None = None) -> list:
    """Свободные слоты на день для блокировки (без занятых, заблокированных и выбранных)."""
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    day_dt = datetime.strptime(date_str, "%Y-%m-%d")
    dow = day_dt.weekday()
    day_schedule = next((s for s in schedule if s["day_of_week"] == dow), None)
    blocked_set = {(b["appointment_date"], b["appointment_time"]) for b in blocked}
    busy_set = {(b["appointment_date"], b["appointment_time"]) for b in busy}
    for p in (pending or []):
        if p[0] == date_str and p[1]:
            blocked_set.add((p[0], p[1]))
    slots = []
    if day_schedule and day_schedule.get("is_working", 1):
        for hour in range(day_schedule["start_hour"], min(day_schedule["end_hour"], LAST_BOOKING_HOUR) + 1):
            t = f"{hour:02d}:00"
            dt = datetime(day_dt.year, day_dt.month, day_dt.day, hour, 0)
            if dt <= datetime.now():
                continue
            if (date_str, t) in blocked_set or (date_str, t) in busy_set:
                continue
            slots.append(t)
    return slots


@router.callback_query(F.data == "admin:block_menu")
async def cb_admin_block_menu(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.update_data(pending_blocks=[], block_mode=None, block_offset=0)
    await safe_edit(callback.message, 
        "✕ Блокировка дат:\n\nВыберите действие:",
        reply_markup=admin_block_menu(),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:block_day")
async def cb_admin_block_day(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    # Не сбрасываем уже выбранные блокировки — можно переключаться между днём и часами
    await state.update_data(block_mode="day", block_offset=0)
    await _render_day_selection(callback, state)
    await callback.answer()


@router.callback_query(F.data == "admin:block_hour")
async def cb_admin_block_hour(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.update_data(block_mode="hour", block_offset=0)
    await _render_day_selection(callback, state)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:block_week:"))
async def cb_admin_block_week(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    _, _, mode, offset_str = callback.data.split(":")
    await state.update_data(block_mode=mode, block_offset=int(offset_str))
    await _render_day_selection(callback, state)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:block_day_select:"))
async def cb_admin_block_day_select(callback: CallbackQuery, state: FSMContext):
    """Добавляет день целиком (все часы) в список блокировок."""
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    _, _, offset_str, date_str = callback.data.split(":")
    offset = int(offset_str)

    data = await state.get_data()
    pending = data.get("pending_blocks", [])

    # Страховка: не даём повторно заблокировать уже полностью заблокированный день
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    if date_str in _fully_blocked_dates(
        [{"date": date_str}], schedule, blocked, pending
    ):
        await callback.answer(f"{date_str} уже заблокирован", show_alert=True)
        return

    if [date_str, None] not in pending:
        pending.append([date_str, None])
        await state.update_data(pending_blocks=pending, block_mode="day", block_offset=offset)
        await callback.answer(f"✕ {date_str} (весь день) добавлен.")
    else:
        await callback.answer(f"{date_str} уже выбран.")
        return

    await _render_day_selection(callback, state)


@router.callback_query(F.data.startswith("admin:block_hour_day:"))
async def cb_admin_block_hour_day(callback: CallbackQuery, state: FSMContext):
    """Показывает часы для блокировки конкретного часа в выбранном дне."""
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    _, _, offset_str, date_str = callback.data.split(":")
    offset = int(offset_str)

    data = await state.get_data()
    pending = data.get("pending_blocks", [])
    day_slots = await _day_available_slots(date_str, pending)

    if not day_slots:
        await callback.answer("На этот день нет свободного времени", show_alert=True)
        return

    await state.update_data(block_mode="hour", block_offset=offset)
    text = f"✦ Заблокировать время на {date_str}:\n\nВыберите время:"
    if pending:
        text += f"\n\nВыбрано для блокировки: {len(pending)}"
    await safe_edit(callback.message, 
        text,
        reply_markup=admin_block_times_keyboard(date_str, day_slots, week_offset=offset, pending_count=len(pending)),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:block_time_select:"))
async def cb_admin_block_time_select(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    _, _, date_str, time_str = callback.data.split(":", 3)

    data = await state.get_data()
    pending = data.get("pending_blocks", [])
    offset = data.get("block_offset", 0)

    if [date_str, time_str] not in pending:
        pending.append([date_str, time_str])
        await state.update_data(pending_blocks=pending, block_mode="hour", block_offset=offset)

    # Вернуться к выбору времени (новый слот больше не показывается)
    day_slots = await _day_available_slots(date_str, pending)
    text = f"✦ Заблокировать время на {date_str}:\n\nВыберите время:"
    if pending:
        text += f"\n\nВыбрано для блокировки: {len(pending)}"
    await safe_edit(callback.message, 
        text,
        reply_markup=admin_block_times_keyboard(date_str, day_slots, week_offset=offset, pending_count=len(pending)),
    )
    await callback.answer(f"✦ {time_str} на {date_str} добавлен.")


@router.callback_query(F.data == "admin:block_confirm")
async def cb_admin_block_confirm(callback: CallbackQuery, state: FSMContext):
    """Применяет все накопленные блокировки и показывает итоговый список."""
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    data = await state.get_data()
    pending = data.get("pending_blocks", [])
    if not pending:
        await callback.answer("Нет выбранных дат для блокировки", show_alert=True)
        return

    for date_str, time_str in pending:
        if time_str:
            await add_blocked_slot(date_str, time_str, None)
        else:
            await block_whole_day(date_str, "весь день")

    await state.update_data(pending_blocks=[], block_mode=None, block_offset=0)

    lines = _pending_summary(pending)
    summary = "✓ Заблокированы даты:\n\n" + "\n".join(lines)
    await sync_schedule_sheet()
    sheets_url = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None

    # Отдельное сообщение с итогом
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.bot.send_message(
        callback.message.chat.id,
        summary,
        reply_markup=admin_main_menu(sheets_url),
    )
    await callback.answer("Блокировка сохранена")


@router.callback_query(F.data == "admin:blocked_list")
async def cb_admin_blocked_list(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    blocked = await get_blocked_slots()
    if not blocked:
        await safe_edit(callback.message, 
            "✦ Заблокированных дат нет.",
            reply_markup=admin_block_menu(),
        )
    else:
        dates_count = len({b["appointment_date"] for b in blocked})
        await safe_edit(callback.message, 
            f"✦ Заблокированные даты ({dates_count}):\n\nВыберите дату для просмотра и разблокировки:",
            reply_markup=admin_blocked_dates_keyboard(blocked),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:blocked_date:"))
async def cb_admin_blocked_date(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    date_str = callback.data.split(":", 2)[2]
    blocked = await get_blocked_slots()
    slots = sorted(b["appointment_time"] for b in blocked if b["appointment_date"] == date_str)
    if not slots:
        await callback.answer("На эту дату блокировок нет", show_alert=True)
        return
    text = (
        f"✦ {date_str}\n\n"
        f"Заблокированные часы: {', '.join(slots)}\n\n"
        f"Нажмите на час, чтобы разблокировать его, или разблокируйте весь день."
    )
    await safe_edit(callback.message, 
        text,
        reply_markup=admin_blocked_date_detail_keyboard(date_str, slots),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:unblock_day:"))
async def cb_admin_unblock_day(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    date_str = callback.data.split(":", 2)[2]
    blocked = await get_blocked_slots()
    for b in blocked:
        if b["appointment_date"] == date_str:
            await remove_blocked_slot(date_str, b["appointment_time"])
    await sync_schedule_sheet()
    await callback.answer(f"Дата {date_str} разблокирована")

    blocked = await get_blocked_slots()
    if not blocked:
        await safe_edit(callback.message, 
            "✦ Заблокированных дат нет.",
            reply_markup=admin_block_menu(),
        )
    else:
        dates_count = len({b["appointment_date"] for b in blocked})
        await safe_edit(callback.message, 
            f"✦ Заблокированные даты ({dates_count}):\n\nВыберите дату для просмотра и разблокировки:",
            reply_markup=admin_blocked_dates_keyboard(blocked),
        )


@router.callback_query(F.data.startswith("admin:unblock:"))
async def cb_admin_unblock(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    _, _, date_str, time_str = callback.data.split(":", 3)
    await remove_blocked_slot(date_str, time_str)
    await sync_schedule_sheet()

    blocked = await get_blocked_slots()
    slots = sorted(b["appointment_time"] for b in blocked if b["appointment_date"] == date_str)
    if not slots:
        dates_count = len({b["appointment_date"] for b in blocked})
        if not blocked:
            await safe_edit(callback.message, 
                "✦ Заблокированных дат нет.",
                reply_markup=admin_block_menu(),
            )
        else:
            await safe_edit(callback.message, 
                f"✦ Заблокированные даты ({dates_count}):\n\nВыберите дату для просмотра и разблокировки:",
                reply_markup=admin_blocked_dates_keyboard(blocked),
            )
    else:
        text = (
            f"✦ {date_str}\n\n"
            f"Заблокированные часы: {', '.join(slots)}\n\n"
            f"Нажмите на час, чтобы разблокировать его, или разблокируйте весь день."
        )
        await safe_edit(callback.message, 
            text,
            reply_markup=admin_blocked_date_detail_keyboard(date_str, slots),
        )
    await callback.answer("Слот разблокирован")


# ------------------------------------------------------------------
# Удаление заказа админом (с причиной)
# ------------------------------------------------------------------

@router.callback_query(F.data.startswith("admin:delete_order:"))
async def cb_admin_delete_order(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order or order["user_id"] is None:
        await callback.answer("Заказ не найден", show_alert=True)
        return

    await state.update_data(admin_delete_order_id=order_id)
    await state.set_state(AdminDeleteOrder.awaiting_reason)
    await safe_edit(callback.message, 
        f"Заказ #{order_id}\n"
        f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
        f"Услуга: {order['service']}\n"
        f"✦ {order['appointment_date']} в {order['appointment_time']}\n\n"
        f"Введите причину отмены (будет отправлена клиенту):"
    )
    await callback.answer()


@router.message(AdminDeleteOrder.awaiting_reason)
async def msg_admin_delete_reason(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not message.text:
        await message.answer("Причина не может быть пустой. Напишите текстом.")
        return
    reason = message.text.strip()
    if not reason:
        await message.answer("Причина не может быть пустой.")
        return

    data = await state.get_data()
    order_id = data.get("admin_delete_order_id")
    order = await get_order(order_id) if order_id else None

    if not order or not order_id:
        await state.clear()
        await message.answer("Заказ не найден.")
        return

    try:
        # Удаляем строку из Google Sheets (до удаления из БД, пока заказ ещё есть)
        if gs_service._initialized:
            label = format_slot_label(order["appointment_date"], order["appointment_time"])
            deleted = gs_service.delete_order_row(label)
            if not deleted:
                log.warning("Строка заказа #%s не найдена в таблице для удаления", order_id)

        # Удаляем заказ из базы данных
        success = await cancel_order(order_id, order["user_id"])

        if not success:
            await state.clear()
            await message.answer(
                f"✕ Не удалось удалить заказ #{order_id}.",
                reply_markup=admin_main_menu(
                    f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit"
                    if GOOGLE_SHEETS_ID
                    else None
                ),
            )
            return

        await sync_schedule_sheet()

        # Уведомляем остальных админов, что запись удалена
        cancel_text = (
            f"✕ Заказ #{order_id} удалён администратором\n"
            f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
            f"Услуга: {order['service']}\n"
            f"✦ {order['appointment_date']} в {order['appointment_time']}\n"
            f"Причина: {reason}\n"
        )
        await notify_admins(message.bot, cancel_text, skip=(message.from_user.id,))

        # Отправляем причину клиенту
        client_notified = True
        try:
            await message.bot.send_message(
                order["user_id"],
                f"✕ Твоя запись #{order_id} отменена администратором.\n"
                f"Услуга: {order['service']}\n"
                f"✦ {order['appointment_date']} в {order['appointment_time']}\n"
                f"Причина: {reason}",
            )
        except Exception as e:
            log.exception("Не удалось уведомить клиента об отмене: %s", e)
            client_notified = False

    except Exception as e:
        log.exception("Ошибка при отмене заказа #%s админом: %s", order_id, e)
        await state.clear()
        await message.answer(
            f"✕ Произошла ошибка при отмене заказа #{order_id}.",
            reply_markup=admin_main_menu(
                f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit"
                if GOOGLE_SHEETS_ID
                else None
            ),
        )
        return

    await state.clear()
    text = f"✓ Заказ #{order_id} удалён."
    if not client_notified:
        text += "\n! Клиента не удалось уведомить."
    await message.answer(
        text,
        reply_markup=admin_main_menu(
            f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit"
            if GOOGLE_SHEETS_ID
            else None
        ),
    )


# ------------------------------------------------------------------
# Fallback: админ пишет текст вне FSM
# ------------------------------------------------------------------

@router.message(IsAdminFilter(), F.text)
async def msg_admin_fallback(message: Message, state: FSMContext):
    current_state = await state.get_state()
    if current_state:
        return
    await message.answer("Админ-панель:", reply_markup=admin_main_menu(
        f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None
    ))
