from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from datetime import datetime, timedelta

from config import GOOGLE_SCHEDULE_SHEET_ID


def admin_main_menu(google_sheets_url: str | None = None) -> InlineKeyboardMarkup:
    schedule_url = (
        f"https://docs.google.com/spreadsheets/d/{GOOGLE_SCHEDULE_SHEET_ID}/edit"
        if GOOGLE_SCHEDULE_SHEET_ID
        else None
    )
    schedule_button = (
        InlineKeyboardButton(text="✦ Расписание мастера", url=schedule_url)
        if schedule_url
        else InlineKeyboardButton(text="✦ Расписание мастера", callback_data="admin:schedule_view")
    )
    buttons = [
        [InlineKeyboardButton(text="✦ Заказы", callback_data="admin:orders")],
        [schedule_button],
        [InlineKeyboardButton(text="✕ Заблокировать дату", callback_data="admin:block_menu")],
        [InlineKeyboardButton(text="✦ Заблокированные даты", callback_data="admin:blocked_list")],
        [InlineKeyboardButton(text="✦ Заблокированные пользователи", callback_data="admin:blocked_users")],
    ]
    if google_sheets_url:
        buttons.append([InlineKeyboardButton(text="✦ Таблица записей", url=google_sheets_url)])
    buttons.append([InlineKeyboardButton(text="✦ Настройки", callback_data="admin:settings")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_schedule_view_keyboard() -> InlineKeyboardMarkup:
    """Клавиатура просмотра расписания мастера с блокировками."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✎ Изменить рабочие часы", callback_data="admin:schedule_master")],
            [InlineKeyboardButton(text="✕ Заблокировать дату", callback_data="admin:block_menu")],
            [InlineKeyboardButton(text="✦ Заблокированные даты", callback_data="admin:blocked_list")],
            [InlineKeyboardButton(text="← Назад в меню", callback_data="admin:back")],
        ]
    )


def admin_schedule_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✦ Показать расписание", callback_data="admin:schedule_view")],
            [InlineKeyboardButton(text="✕ Заблокировать дату", callback_data="admin:block_menu")],
            [InlineKeyboardButton(text="✦ Заблокированные даты", callback_data="admin:blocked_list")],
            [InlineKeyboardButton(text="← Назад в меню", callback_data="admin:back")],
        ]
    )


def admin_block_menu(pending_count: int = 0) -> InlineKeyboardMarkup:
    """Главное меню блокировки: день или часы."""
    buttons = [
        [InlineKeyboardButton(text="✦ Заблокировать день целиком", callback_data="admin:block_day")],
        [InlineKeyboardButton(text="✦ Заблокировать часы в день", callback_data="admin:block_hour")],
        [InlineKeyboardButton(text="✦ Заблокированные даты", callback_data="admin:blocked_list")],
    ]
    if pending_count:
        buttons.append([InlineKeyboardButton(text=f"✓ Подтвердить блокировку ({pending_count})", callback_data="admin:block_confirm")])
    buttons.append([InlineKeyboardButton(text="← Назад в меню", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_block_days_keyboard(
    days: list,
    mode: str,
    week_offset: int,
    pending_count: int = 0,
    has_prev: bool = False,
    has_next: bool = True,
) -> InlineKeyboardMarkup:
    """Клавиатура выбора дня для блокировки.

    mode: "day" — блокировать день целиком, "hour" — выбрать день и часы.
    """
    prefix = "admin:block_day_select" if mode == "day" else "admin:block_hour_day"
    buttons = []
    row = []
    for d in days:
        if d["has_slots"]:
            label = f"{d['weekday_short']}, {d['day']} {d['month_name'][:3]}"
        else:
            label = f"{d['weekday_short']}, {d['day']} {d['month_name'][:3]} (занято)"
        row.append(InlineKeyboardButton(text=label, callback_data=f"{prefix}:{week_offset}:{d['date']}"))
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    nav = []
    if has_prev:
        nav.append(InlineKeyboardButton(text="← Предыдущая неделя", callback_data=f"admin:block_week:{mode}:{week_offset - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton(text="Следующая неделя →", callback_data=f"admin:block_week:{mode}:{week_offset + 1}"))
    if nav:
        buttons.append(nav)

    if mode == "day":
        buttons.append([InlineKeyboardButton(text="✦ Добавить часы в другой день", callback_data="admin:block_hour")])
    else:
        buttons.append([InlineKeyboardButton(text="✦ Добавить день целиком", callback_data="admin:block_day")])
    if pending_count:
        buttons.append([InlineKeyboardButton(text=f"✓ Подтвердить блокировку ({pending_count})", callback_data="admin:block_confirm")])
    buttons.append([InlineKeyboardButton(text="✕ Отмена", callback_data="admin:block_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_block_times_keyboard(date_str: str, slots: list, week_offset: int = 0, pending_count: int = 0) -> InlineKeyboardMarkup:
    """Клавиатура выбора времени для блокировки (две строки)."""
    buttons = []
    mid = (len(slots) + 1) // 2
    first_row = slots[:mid]
    second_row = slots[mid:]

    if first_row:
        buttons.append([InlineKeyboardButton(text=t, callback_data=f"admin:block_time_select:{date_str}:{t}") for t in first_row])
    if second_row:
        buttons.append([InlineKeyboardButton(text=t, callback_data=f"admin:block_time_select:{date_str}:{t}") for t in second_row])

    buttons.append([InlineKeyboardButton(text="← Назад к дням", callback_data=f"admin:block_week:hour:{week_offset}")])
    if pending_count:
        buttons.append([InlineKeyboardButton(text=f"✓ Подтвердить блокировку ({pending_count})", callback_data="admin:block_confirm")])
    buttons.append([InlineKeyboardButton(text="✕ Отмена", callback_data="admin:block_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_blocked_dates_keyboard(blocked: list) -> InlineKeyboardMarkup:
    """Список заблокированных дат (по одной строке на дату)."""
    buttons = []
    dates = sorted({b["appointment_date"] for b in blocked})
    for date_str in dates:
        count = sum(1 for b in blocked if b["appointment_date"] == date_str)
        buttons.append([InlineKeyboardButton(text=f"✦ {date_str} ({count} слот.)", callback_data=f"admin:blocked_date:{date_str}")])
    buttons.append([InlineKeyboardButton(text="← Назад в меню", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_blocked_date_detail_keyboard(date_str: str, slots: list) -> InlineKeyboardMarkup:
    """Детали заблокированной даты: разблокировка отдельных часов или всего дня."""
    buttons = []
    row = []
    for t in slots:
        row.append(InlineKeyboardButton(text=t, callback_data=f"admin:unblock:{date_str}:{t}"))
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="✦ Разблокировать весь день", callback_data=f"admin:unblock_day:{date_str}")])
    buttons.append([InlineKeyboardButton(text="← К списку дат", callback_data="admin:blocked_list")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_orders_list_keyboard(orders: list, page: int, total_pages: int,
                               mode: str = "active") -> InlineKeyboardMarkup:
    buttons = []
    for o in orders:
        status_emoji = {"new": "✦", "confirmed": "✓", "cancelled": "✕", "done": "✓"}.get(o["status"], "✦")
        promo = "🎁 " if o.get("is_promo") else ""
        label = f"{status_emoji} {promo}#{o['id']} — {o['first_name']} {o['appointment_date']}"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"admin:order:{o['id']}")])

    prefix = "admin:orders_done_page" if mode == "done" else "admin:orders_page"
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton(text="← Назад", callback_data=f"{prefix}:{page-1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton(text="Вперёд →", callback_data=f"{prefix}:{page+1}"))
    if nav:
        buttons.append(nav)

    if mode == "done":
        buttons.append([InlineKeyboardButton(text="✦ Все заказы", callback_data="admin:orders")])
    else:
        buttons.append([InlineKeyboardButton(text="✓ Завершённые", callback_data="admin:orders_done")])
    buttons.append([InlineKeyboardButton(text="← Назад в меню", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_order_detail_keyboard(order_id: int, is_blocked: bool = False) -> InlineKeyboardMarkup:
    if is_blocked:
        block_row = [InlineKeyboardButton(text="✦ Разблокировать клиента", callback_data=f"admin:unblock_user:{order_id}")]
    else:
        block_row = [InlineKeyboardButton(text="✕ Заблокировать клиента", callback_data=f"admin:block_user:{order_id}")]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✦ Чат с клиентом", callback_data=f"admin:chat:{order_id}")],
            block_row,
            [InlineKeyboardButton(text="✦ Добавить комментарий", callback_data=f"admin:comment:{order_id}")],
            [InlineKeyboardButton(text="✦ Сменить статус", callback_data=f"admin:status:{order_id}")],
            [InlineKeyboardButton(text="✕ Удалить заказ", callback_data=f"admin:delete_order:{order_id}")],
            [InlineKeyboardButton(text="← К списку заказов", callback_data="admin:orders")],
        ]
    )


def admin_blocked_users_keyboard(users: list) -> InlineKeyboardMarkup:
    """Список заблокированных пользователей с кнопками разблокировки."""
    buttons = []
    for u in users:
        name = u.get("username")
        label = f"@{name}" if name else (u.get("first_name") or f"ID {u['user_id']}")
        buttons.append([
            InlineKeyboardButton(
                text=f"✦ Разблокировать {label}",
                callback_data=f"admin:unblock_user_id:{u['user_id']}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="← Назад в меню", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_status_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✦ Новый", callback_data=f"admin:setstatus:{order_id}:new")],
            [InlineKeyboardButton(text="✓ Подтверждён", callback_data=f"admin:setstatus:{order_id}:confirmed")],
            [InlineKeyboardButton(text="✕ Отменён", callback_data=f"admin:setstatus:{order_id}:cancelled")],
            [InlineKeyboardButton(text="✓ Завершён", callback_data=f"admin:setstatus:{order_id}:done")],
            [InlineKeyboardButton(text="← Назад", callback_data=f"admin:order:{order_id}")],
        ]
    )


def admin_worktime_menu(schedule: list) -> InlineKeyboardMarkup:
    dow_names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    buttons = []
    for s in schedule:
        status = "✓" if s["is_working"] else "✕"
        label = f"{dow_names[s['day_of_week']]} {s['start_hour']:02d}:00-{s['end_hour']:02d}:00 {status}"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"admin:worktime:{s['day_of_week']}")])
    buttons.append([InlineKeyboardButton(text="← Назад", callback_data="admin:schedule")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def admin_delete_confirm_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Клавиатура подтверждения удаления заказа."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✕ Удалить безвозвратно", callback_data=f"admin:delete_confirm:{order_id}")],
            [InlineKeyboardButton(text="← Назад к заказу", callback_data=f"admin:order:{order_id}")],
        ]
    )


def admin_visit_confirm_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Кнопки подтверждения, что клиент пришёл на запись."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✓ Запись прошла", callback_data=f"admin:visit_done:{order_id}")],
            [InlineKeyboardButton(text="✕ Клиент не пришёл", callback_data=f"admin:visit_missed:{order_id}")],
        ]
    )


def admin_block_confirm_keyboard(blocked_list: list) -> InlineKeyboardMarkup:
    """Клавиатура подтверждения блокировки списка слотов."""
    buttons = [
        [InlineKeyboardButton(text="✓ Подтвердить блокировку", callback_data="admin:block_confirm")],
        [InlineKeyboardButton(text="✕ Отмена", callback_data="admin:block_menu")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)
