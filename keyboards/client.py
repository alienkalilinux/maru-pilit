from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton,
)
from datetime import datetime, timedelta

from config import LAST_BOOKING_HOUR

WEEKDAYS_RU_SHORT = {0: "Пн", 1: "Вт", 2: "Ср", 3: "Чт", 4: "Пт", 5: "Сб", 6: "Вс"}
WEEKDAYS_RU_FULL = {0: "Понедельник", 1: "Вторник", 2: "Среда", 3: "Четверг", 4: "Пятница", 5: "Суббота", 6: "Воскресенье"}
MONTHS_RU_SHORT = {1: "янв", 2: "фев", 3: "мар", 4: "апр", 5: "мая", 6: "июн", 7: "июл", 8: "авг", 9: "сен", 10: "окт", 11: "ноя", 12: "дек"}
MONTHS_RU = {1: "января", 2: "февраля", 3: "марта", 4: "апреля", 5: "мая", 6: "июня", 7: "июля", 8: "августа", 9: "сентября", 10: "октября", 11: "ноября", 12: "декабря"}


def format_slot_label(date_str: str, time_str: str) -> str:
    """Форматирует дату-время как 'Понедельник 7 декабря в 12:00'."""
    dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    return f"{WEEKDAYS_RU_FULL[dt.weekday()]} {dt.day} {MONTHS_RU[dt.month]} в {dt.strftime('%H:%M')}"


def client_main_menu(has_orders: bool = True) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text="✦ Записаться", callback_data="client:book")],
        [InlineKeyboardButton(text="🎁 Акции", callback_data="client:promo")],
    ]
    if has_orders:
        buttons.append([InlineKeyboardButton(text="✦ Мои записи", callback_data="client:my_orders")])
    buttons += [
        [InlineKeyboardButton(text="✦ Обо мне", callback_data="client:about")],
        [InlineKeyboardButton(text="✦ Помощь", callback_data="client:help")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def services_keyboard(services: list) -> InlineKeyboardMarkup:
    buttons = []
    for s in services:
        label = f"{s['name']} — {s['price']} ₽"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"order:svc:{s['id']}")])
    buttons.append([InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def designs_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Простой дизайн — + 500 ₽", callback_data="order:design:Простой дизайн:500")],
            [InlineKeyboardButton(text="Сложный дизайн — + 1 000 ₽", callback_data="order:design:Сложный дизайн:1000")],
            [InlineKeyboardButton(text="Пропустить", callback_data="order:design:Без дизайна:0")],
            [InlineKeyboardButton(text="← Назад к услугам", callback_data="order:back_to_services")],
            [InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")],
        ]
    )


def promo_keyboard() -> InlineKeyboardMarkup:
    """Кнопки акции «Маникюр-сюрприз»: с наращиванием и без."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✦ С наращиванием — 2.500₽", callback_data="promo:surprise:extension")],
            [InlineKeyboardButton(text="✦ Без наращивания — 2.000₽", callback_data="promo:surprise:natural")],
            [InlineKeyboardButton(text="← Назад в главное меню", callback_data="client:back_to_menu")],
        ]
    )


def slot_is_free(day_str: str, hour: int, blocked_set: set, busy_set: set,
                 occupied_hours: int = 1) -> bool:
    """Свободен ли час начала, если процедура займёт occupied_hours часов.

    Запись блокирует своё время и все часы процедуры вместе с перерывом,
    поэтому проверяем весь диапазон.
    """
    for i in range(max(1, occupied_hours)):
        key = (day_str, f"{hour + i:02d}:00")
        if key in blocked_set or key in busy_set:
            return False
    return True


def generate_week_days(
    week_offset: int = 0,
    master_schedule: list | None = None,
    blocked_slots: list | None = None,
    busy_slots: list | None = None,
    occupied_hours: int = 1,
) -> list:
    """
    Генерирует дни недели (Пн–Вс) с доступными слотами.
    Учитывает расписание мастера, заблокированные слоты и уже занятые заказы.
    occupied_hours — сколько часов занимает выбранная услуга вместе с перерывом.
    """
    if master_schedule is None:
        master_schedule = []
    if blocked_slots is None:
        blocked_slots = []
    if busy_slots is None:
        busy_slots = []

    # Индексируем расписание по дню недели
    schedule_by_dow = {}
    for s in master_schedule:
        schedule_by_dow[s["day_of_week"]] = s

    # Множества заблокированных и занятых (date, time)
    blocked_set = {(b["appointment_date"], b["appointment_time"]) for b in blocked_slots}
    busy_set = {(b["appointment_date"], b["appointment_time"]) for b in busy_slots}

    today = datetime.now().date()
    monday = today - timedelta(days=today.weekday())
    monday += timedelta(weeks=week_offset)

    days = []
    for i in range(7):
        day = monday + timedelta(days=i)
        dow = day.weekday()
        day_schedule = schedule_by_dow.get(dow)

        # Не показываем сегодня и прошедшие дни — запись только на следующий день и далее
        if day <= today:
            continue

        day_slots = []
        if day_schedule and day_schedule.get("is_working", 1):
            start_h = day_schedule["start_hour"]
            end_h = min(day_schedule["end_hour"], LAST_BOOKING_HOUR) + 1
            for hour in range(start_h, end_h):
                t = f"{hour:02d}:00"
                dt = datetime(day.year, day.month, day.day, hour, 0)
                # Не показываем прошедшее время
                if dt <= datetime.now():
                    continue
                # Пропускаем заблокированные и занятые часы — с учётом
                # полной длительности процедуры и перерыва после неё.
                if not slot_is_free(day.strftime("%Y-%m-%d"), hour, blocked_set,
                                    busy_set, occupied_hours):
                    continue
                day_slots.append(t)

        days.append({
            "date": day.strftime("%Y-%m-%d"),
            "weekday_short": WEEKDAYS_RU_SHORT[dow],
            "weekday_full": WEEKDAYS_RU_FULL[dow],
            "day": day.day,
            "month": day.month,
            "month_name": MONTHS_RU[day.month],
            "slots": day_slots,
            "has_slots": len(day_slots) > 0,
            "is_today": day == today,
            "is_working": bool(day_schedule and day_schedule.get("is_working", 1)),
        })
    return days


def days_keyboard(days: list, week_offset: int, has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    for d in days:
        # Клиенту показываем только дни со свободными слотами.
        # Полностью заблокированные, нерабочие и занятые дни скрываем.
        if not d["has_slots"]:
            continue
        label = f"{d['weekday_short']}, {d['day']} {d['month_name'][:3]}"
        row.append(InlineKeyboardButton(text=label, callback_data=f"order:day:{d['date']}"))
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    nav = []
    if has_prev:
        nav.append(InlineKeyboardButton(text="← Предыдущая неделя", callback_data=f"order:week:{week_offset - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton(text="Следующая неделя →", callback_data=f"order:week:{week_offset + 1}"))
    if nav:
        buttons.append(nav)

    buttons.append([InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def times_keyboard(date_str: str, slots: list) -> InlineKeyboardMarkup:
    buttons = []
    mid = (len(slots) + 1) // 2
    first_row = slots[:mid]
    second_row = slots[mid:]

    row1 = [InlineKeyboardButton(text=t, callback_data=f"order:time:{date_str}:{t}") for t in first_row]
    buttons.append(row1)
    if second_row:
        row2 = [InlineKeyboardButton(text=t, callback_data=f"order:time:{date_str}:{t}") for t in second_row]
        buttons.append(row2)

    buttons.append([InlineKeyboardButton(text="← Назад к дням", callback_data="order:back_to_days")])
    buttons.append([InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def order_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✓ Подтвердить запись", callback_data="order:confirm")],
            [InlineKeyboardButton(text="✦ Изменить", callback_data="order:change")],
            [InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")],
        ]
    )


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")]
        ]
    )


def comment_keyboard() -> InlineKeyboardMarkup:
    """Комментарий можно пропустить — ввод не обязателен."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Пропустить", callback_data="order:skip_comment")],
            [InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")],
        ]
    )


def name_keyboard() -> InlineKeyboardMarkup:
    """Имя можно пропустить — возьмём имя из Telegram."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Пропустить", callback_data="order:skip_name")],
            [InlineKeyboardButton(text="✕ Отмена — в главное меню", callback_data="order:cancel")],
        ]
    )


def phone_keyboard() -> ReplyKeyboardMarkup:
    """Кнопка «Поделиться контактом» на шаге ввода телефона."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Поделиться контактом", request_contact=True)],
            [KeyboardButton(text="✕ Отмена — в главное меню")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def day_before_keyboard(order_id: int) -> InlineKeyboardMarkup:
    """Кнопки под напоминанием за сутки: подтвердить визит или отменить запись."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✓ Приду", callback_data=f"day:come:{order_id}")],
            [InlineKeyboardButton(text="✕ Отменить запись", callback_data=f"client:cancel_order:{order_id}")],
        ]
    )


def my_orders_keyboard(orders: list) -> InlineKeyboardMarkup:
    buttons = []
    for o in orders:
        promo = "🎁 " if o.get("is_promo") else ""
        label = f"{promo}Заказ #{o['id']} — {o['appointment_date']} {o['appointment_time']}"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"client:order:{o['id']}")])
    buttons.append([InlineKeyboardButton(text="← Назад в меню", callback_data="client:back_to_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def order_detail_keyboard(order_id: int, can_cancel: bool = True) -> InlineKeyboardMarkup:
    """Клавиатура деталей заказа для клиента с кнопкой отмены."""
    buttons = []
    if can_cancel:
        buttons.append([InlineKeyboardButton(text="✕ Отменить запись", callback_data=f"client:cancel_order:{order_id}")])
    buttons.append([InlineKeyboardButton(text="← Назад в меню", callback_data="client:back_to_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def back_to_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="← Назад в главное меню", callback_data="client:back_to_menu")]
        ]
    )
