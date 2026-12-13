import logging
from datetime import datetime

from aiogram import Router, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, PhotoSize

from config import BOT_TOKEN, is_admin, GOOGLE_SHEETS_ID, DEFAULT_MASTER_SCHEDULE, ADMIN_IDS, LAST_BOOKING_HOUR, service_occupied_hours
from database import (
    upsert_user, add_order, get_order, get_orders, get_order_messages,
    add_order_message, get_user, set_user_phone, set_google_sheets_row,
    cancel_order,
    init_master_schedule, get_master_schedule, get_blocked_slots, get_busy_slots,
    update_master_schedule, is_user_blocked,
    get_pending_nail_feedback, mark_nail_feedback_answered,
)
from services.google_sheets import gs_service
from services.schedule_sheet import sync_schedule_sheet
from services.followups import schedule_visit_followups
from keyboards.client import (
    client_main_menu, services_keyboard, designs_keyboard,
    generate_week_days, days_keyboard, times_keyboard, slot_is_free,
    order_confirm_keyboard, my_orders_keyboard, order_detail_keyboard,
    cancel_keyboard, back_to_menu_keyboard, promo_keyboard,
    format_slot_label,
    WEEKDAYS_RU_FULL, MONTHS_RU,
)
from keyboards.admin import admin_main_menu
from middlewares.admin_filter import IsNotAdminFilter
from utils import safe_edit, safe_edit_markup

router = Router()
log = logging.getLogger(__name__)


def _days_message(days: list) -> str:
    """Текст выбора даты. Если свободных дней нет — подсказывает листнуть неделю."""
    if any(d["has_slots"] for d in days):
        return (
            "===== ДАТА И ВРЕМЯ =====\n\n"
            "Когда тебе будет удобно прийти?\n\n"
            "ДОСТУПНОЕ ВРЕМЯ\n"
            "Пожалуйста, выбери свободную дату из списка ниже:\n\n"
            "-------------------------\n"
        )
    return (
        "===== ДАТА И ВРЕМЯ =====\n\n"
        "На этой неделе свободных дат нет.\n\n"
        "Перейди на следующую неделю кнопкой ниже.\n"
    )


def _promo_note(data: dict) -> str:
    """Строка-пометка для экрана проверки данных, если заказ по акции."""
    if data.get("is_promo"):
        return "🎁 АКЦИЯ «МАНИКЮР-СЮРПРИЗ»\n\n"
    return ""


def _comment_prompt(data: dict) -> str:
    """Текст шага комментария. Для акции просим 3 нежелательных детали."""
    if data.get("is_promo"):
        return (
            "===== ТВОИ ДАННЫЕ =====\n\n"
            "Остался последний шаг перед сюрпризом 🎁\n\n"
            "КОММЕНТАРИЙ\n"
            "Напиши 3 вещи, которые точно не хочешь видеть на ногтях\n"
            "(например: «без страз», «не красный», «без геометрии»).\n\n"
            "-------------------------\n"
        )
    return (
        "===== ТВОИ ДАННЫЕ =====\n\n"
        "Давай добавим пару штрихов.\n\n"
        "КОММЕНТАРИЙ\n"
        "Есть ли у тебя особые пожелания к маникюру?\n"
        "Можешь прикрепить референс в виде ссылки на Pinterest или просто фото.\n"
        "(Если нет, просто напиши «Нет» или «-»)\n\n"
        "-------------------------\n"
    )


# ---------------------------------------------------------------------------
# FSM создания заказа
# ---------------------------------------------------------------------------

class OrderCreation(StatesGroup):
    choosing_service = State()
    choosing_design = State()
    choosing_day = State()
    choosing_time = State()
    confirming_details = State()
    entering_name = State()
    entering_phone = State()
    entering_comment = State()
    confirming = State()


# ---------------------------------------------------------------------------
# Услуги и дизайн (как на прайсе из скрина)
# ---------------------------------------------------------------------------

SERVICES = [
    {"id": 1, "name": "Маникюр без покрытия", "price": 1000},
    {"id": 2, "name": "Маникюр коротких ногтей", "price": 1500},
    {"id": 3, "name": "Коррекция наращивания", "price": 2000},
    {"id": 4, "name": "Наращивание", "price": 2500},
    {"id": 5, "name": "Снятие покрытия", "price": 500},
]

# Акция «Маникюр-сюрприз»: услуга и цена зависят от наращивания.
PROMO_SURPRISE = {
    "extension": {
        "name": "Маникюр-сюрприз (с наращиванием)",
        "price": 2500,
    },
    "natural": {
        "name": "Маникюр-сюрприз (без наращивания)",
        "price": 2000,
    },
}

PROMO_TEXT = (
    "===== АКЦИИ =====\n\n"
    "🎁 МАНИКЮР-СЮРПРИЗ\n"
    "Доверься моему вкусу в дизайне!\n\n"
    "Как это работает:\n"
    "✦ Длину и форму ты выбираешь сама.\n"
    "✦ Пишешь 3 вещи, которые точно не хочешь видеть на ногтях "
    "(например: «без страз», «не красный», «без геометрии»).\n"
    "✦ Остальное — дизайн, цвет, декор — я придумываю сама под твой стиль.\n\n"
    "Стоимость:\n"
    "✦ С наращиванием — 2.500₽\n"
    "✦ Без наращивания — 2.000₽\n\n"
    "---\n\n"
    "Готова к сюрпризу? Жми кнопку ниже 👇"
)


async def _edit_or_answer(message: Message, text: str, reply_markup=None):
    if await safe_edit(message, text, reply_markup=reply_markup):
        return
    await message.answer(text, reply_markup=reply_markup)


# ---------------------------------------------------------------------------
# Команда /start — главное меню (InlineKeyboardMarkup)
# ---------------------------------------------------------------------------

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await upsert_user(message.from_user.id, message.from_user.username, message.from_user.first_name)

    if is_admin(message.from_user.id):
        sheets_url = f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit" if GOOGLE_SHEETS_ID else None
        await message.answer(
            "✦ Админ-панель мастера",
            reply_markup=admin_main_menu(sheets_url),
        )
    else:
        welcome_text = (
            "===== ДОБРО ПОЖАЛОВАТЬ =====\n\n"
            "Привет, я МАРУСЯ 💅\n"
            "Давай сделаем маникюр, который станет той самой вишенкой на торте в твоём образе 🍒\n\n"
            "Выбирай услугу:\n\n"
            "ОСНОВНЫЕ УСЛУГИ\n"
            "✦ Маникюр без покрытия — 1.000₽\n"
            "✦ Маникюр коротких ногтей — 1.500₽\n"
            "✦ Коррекция наращивания — 2.000₽\n"
            "✦ Наращивание — 2.500₽\n"
            "✦ Снятие покрытия — 500₽\n\n"
            "ДИЗАЙН НОГТЕЙ\n"
            "✦ Однотон — + 0₽\n"
            "✦ Простой дизайн — + 500₽\n"
            "✦ Сложный дизайн — + 1.000₽\n\n"
            "-------------------------\n"
            "Для выбора услуги и записи нажми на кнопку ниже."
        )
        await message.answer(welcome_text, reply_markup=client_main_menu())


@router.message(Command("help"))
async def cmd_help(message: Message):
    if is_admin(message.from_user.id):
        await message.answer("Админ-панель: ✦ Заказы, ✦ Расписание, ✦ Настройки.")
        return
    await message.answer(
        "✦ Записаться — создать новую запись на маникюр\n"
        "🎁 Акции — маникюр-сюрприз по специальной цене\n"
        "✦ Мои записи — твои текущие записи\n"
        "✦ Обо мне — обо мне и моём подходе к маникюру\n"
        "✦ Помощь — эта справка",
        reply_markup=client_main_menu(),
    )


@router.callback_query(F.data == "client:help")
async def cb_client_help(callback: CallbackQuery):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await safe_edit(callback.message, 
        "✦ Записаться — создать новую запись на маникюр\n"
        "🎁 Акции — маникюр-сюрприз по специальной цене\n"
        "✦ Мои записи — твои текущие записи\n"
        "✦ Обо мне — обо мне и моём подходе к маникюру\n"
        "✦ Помощь — эта справка",
        reply_markup=client_main_menu(),
    )
    await callback.answer()


# ============================================================================
# ОБО МНЕ
# ============================================================================

@router.callback_query(F.data == "client:about")
async def cb_client_about(callback: CallbackQuery):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return

    about_text = (
        "===== ОБО МНЕ =====\n\n"
        "привет, я МАРУСЯ 💅\n\n"
        "и это мой маленький мир красивых ноготочков🤍\n\n"
        "делаю маникюр больше 2 лет, прошла более пяти курсов от топовых мастеров "
        "и конгресс BeautyDay - чтобы ты получала не «ну норм», а «ВАУ, какие красивые»✨\n\n"
        "больше всего люблю красивые квадраты и дизайны, которые дополняют твой образ "
        "и стиль. не просто ногти, а деталь, которая делает лук целым🎀\n\n"
        "принимаю дома - уютно, тепло, с фильмами, конфетками и приятными разговорами. "
        "приходи не только за маникюром, но и отдохнуть душой 🤍\n\n"
        "буду рада видеть тебя 🫶\n"
        "твоя МАРУ!!"
    )
    await safe_edit(callback.message, about_text, reply_markup=back_to_menu_keyboard())
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: акции
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "client:promo")
async def cb_client_promo(callback: CallbackQuery):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await safe_edit(callback.message, PROMO_TEXT, reply_markup=promo_keyboard())
    await callback.answer()


@router.callback_query(F.data.startswith("promo:surprise:"))
async def cb_promo_surprise(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    if await is_user_blocked(callback.from_user.id):
        await callback.answer(
            "✕ Твой аккаунт заблокирован. Создание записей недоступно.",
            show_alert=True,
        )
        return

    promo_type = callback.data.split(":")[2]
    promo = PROMO_SURPRISE.get(promo_type)
    if not promo:
        await callback.answer("Неизвестная команда", show_alert=True)
        return

    await state.clear()
    await state.update_data(
        service_id=None,
        service_name=promo["name"],
        service_price=promo["price"],
        design_name="Сюрприз от мастера",
        design_price=0,
        is_promo=1,
        week_offset=0,
        photo_file_id=None,
    )
    await state.set_state(OrderCreation.choosing_day)

    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    occupied = service_occupied_hours(promo["name"])
    days = generate_week_days(0, schedule, blocked, busy, occupied_hours=occupied)

    time_text = _days_message(days)
    await safe_edit(callback.message, time_text, reply_markup=days_keyboard(days, 0, has_prev=False, has_next=True))
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: выбор услуги (кнопка из главного меню) — Шаг 1
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "client:book")
async def cb_client_book(callback: CallbackQuery, state: FSMContext):
    log.info("cb_client_book: user_id=%s is_admin=%s", callback.from_user.id, is_admin(callback.from_user.id))
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    if await is_user_blocked(callback.from_user.id):
        await callback.answer(
            "✕ Твой аккаунт заблокирован. Создание записей недоступно.",
            show_alert=True,
        )
        return
    await state.clear()
    await state.set_state(OrderCreation.choosing_service)
    service_text = (
        "===== ВЫБОР УСЛУГИ =====\n\n"
        "Пожалуйста, выбери, что ты хочешь сделать:\n\n"
        "ОСНОВНЫЕ УСЛУГИ\n"
        "✦ Маникюр без покрытия — 1.000₽\n"
        "✦ Маникюр коротких ногтей — 1.500₽\n"
        "✦ Коррекция наращивания — 2.000₽\n"
        "✦ Наращивание — 2.500₽\n"
        "✦ Снятие покрытия — 500₽\n\n"
        "-------------------------\n"
        "Нажми на кнопку ниже, чтобы выбрать услугу."
    )
    await safe_edit(callback.message, service_text, reply_markup=services_keyboard(SERVICES))
    await callback.answer()


@router.callback_query(OrderCreation.choosing_service, F.data.startswith("order:svc:"))
async def cb_choose_service(callback: CallbackQuery, state: FSMContext):
    log.info("cb_choose_service: user_id=%s service=%s", callback.from_user.id, callback.data)
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    svc_id = int(callback.data.split(":")[2])
    service = next((s for s in SERVICES if s["id"] == svc_id), None)
    if not service:
        await callback.answer("Неизвестная команда", show_alert=True)
        return

    await state.update_data(
        service_id=svc_id,
        service_name=service["name"],
        service_price=service["price"],
        design_name="Без дизайна",
        design_price=0,
        is_promo=0,
        week_offset=0,
        photo_file_id=None,
    )
    await state.set_state(OrderCreation.choosing_design)
    design_text = (
        "===== ВЫБОР ДИЗАЙНА =====\n\n"
        "Как оформим твои ноготки?\n\n"
        "ДИЗАЙН НОГТЕЙ\n"
        "✦ Однотон — + 0₽\n"
        "✦ Простой дизайн — + 500₽\n"
        "✦ Сложный дизайн — + 1.000₽\n\n"
        "-------------------------\n"
        "Нажми на кнопку ниже, чтобы выбрать дизайн."
    )
    await safe_edit(callback.message, design_text, reply_markup=designs_keyboard())
    await callback.answer()


@router.callback_query(OrderCreation.choosing_design, F.data.startswith("order:design:"))
async def cb_choose_design(callback: CallbackQuery, state: FSMContext):
    log.info("cb_choose_design: user_id=%s data=%s", callback.from_user.id, callback.data)
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    parts = callback.data.split(":")
    design_name = parts[2]
    design_price = int(parts[3])

    await state.update_data(design_name=design_name, design_price=design_price)
    await state.set_state(OrderCreation.choosing_day)

    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    data = await state.get_data()
    occupied = service_occupied_hours(data.get("service_name", ""))
    days = generate_week_days(0, schedule, blocked, busy, occupied_hours=occupied)

    time_text = _days_message(days)
    await safe_edit(callback.message, time_text, reply_markup=days_keyboard(days, 0, has_prev=False, has_next=True))
    await callback.answer()


@router.callback_query(OrderCreation.choosing_service, F.data == "order:back_to_services")
async def cb_back_to_services(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.set_state(OrderCreation.choosing_service)
    service_text = (
        "===== ВЫБОР УСЛУГИ =====\n\n"
        "Пожалуйста, выбери, что ты хочешь сделать:\n\n"
        "ОСНОВНЫЕ УСЛУГИ\n"
        "✦ Маникюр без покрытия — 1.000₽\n"
        "✦ Маникюр коротких ногтей — 1.500₽\n"
        "✦ Коррекция наращивания — 2.000₽\n"
        "✦ Наращивание — 2.500₽\n"
        "✦ Снятие покрытия — 500₽\n\n"
        "-------------------------\n"
        "Нажми на кнопку ниже, чтобы выбрать услугу."
    )
    await safe_edit(callback.message, service_text, reply_markup=services_keyboard(SERVICES))
    await callback.answer()


# ---------------------------------------------------------------------------
# Навигация по неделям (выбор дня)
# ---------------------------------------------------------------------------

@router.callback_query(OrderCreation.choosing_day, F.data.startswith("order:week:"))
async def cb_choose_week(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    offset = int(callback.data.split(":")[2])
    if offset < 0:
        await callback.answer("Нельзя выбрать прошедшую неделю", show_alert=True)
        return

    await state.update_data(week_offset=offset)
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    data = await state.get_data()
    occupied = service_occupied_hours(data.get("service_name", ""))
    days = generate_week_days(offset, schedule, blocked, busy, occupied_hours=occupied)
    has_prev = offset > 0

    time_text = _days_message(days)
    await safe_edit(callback.message, time_text, reply_markup=days_keyboard(days, offset, has_prev=has_prev, has_next=True))
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: выбор дня
# ---------------------------------------------------------------------------

@router.callback_query(OrderCreation.choosing_day, F.data.startswith("order:day:"))
async def cb_choose_day(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    date_str = callback.data.split(":")[2]

    day_dt = datetime.strptime(date_str, "%Y-%m-%d")
    if day_dt.date() < datetime.now().date():
        await callback.answer("Этот день уже прошёл", show_alert=True)
        return

    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    data = await state.get_data()
    occupied = service_occupied_hours(data.get("service_name", ""))

    dow = day_dt.weekday()
    day_schedule = None
    for s in schedule:
        if s["day_of_week"] == dow:
            day_schedule = s
            break

    day_slots = []
    if day_schedule and day_schedule.get("is_working", 1):
        start_h = day_schedule["start_hour"]
        end_h = min(day_schedule["end_hour"], LAST_BOOKING_HOUR) + 1
        blocked_set = {(b["appointment_date"], b["appointment_time"]) for b in blocked}
        busy_set = {(b["appointment_date"], b["appointment_time"]) for b in busy}
        for hour in range(start_h, end_h):
            t = f"{hour:02d}:00"
            dt = datetime(day_dt.year, day_dt.month, day_dt.day, hour, 0)
            if dt <= datetime.now():
                continue
            if not slot_is_free(date_str, hour, blocked_set, busy_set, occupied):
                continue
            day_slots.append(t)

    if not day_slots:
        await callback.answer("На этот день нет свободного времени", show_alert=True)
        return

    await state.update_data(appointment_date=date_str)
    await state.set_state(OrderCreation.choosing_time)

    time_text = (
        "===== ДАТА И ВРЕМЯ =====\n\n"
        "Когда тебе будет удобно прийти?\n\n"
        "ДОСТУПНОЕ ВРЕМЯ\n"
        "Пожалуйста, выбери свободную дату и время из списка ниже:\n\n"
        "-------------------------\n"
    )
    await safe_edit(callback.message, time_text, reply_markup=times_keyboard(date_str, day_slots))
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: выбор времени
# ---------------------------------------------------------------------------

@router.callback_query(OrderCreation.choosing_time, F.data.startswith("order:time:"))
async def cb_choose_time(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    parts = callback.data.split(":")
    date_str = parts[2]
    time_str = f"{parts[3]}:{parts[4]}"

    slot_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    if slot_dt <= datetime.now():
        await callback.answer("Это время уже прошло", show_alert=True)
        return

    busy = await get_busy_slots()
    blocked = await get_blocked_slots()
    data = await state.get_data()
    occupied = service_occupied_hours(data.get("service_name", ""))
    busy_set = {(b["appointment_date"], b["appointment_time"]) for b in busy}
    blocked_set = {(b["appointment_date"], b["appointment_time"]) for b in blocked}
    hour = int(time_str.split(":")[0])
    if not slot_is_free(date_str, hour, blocked_set, busy_set, occupied):
        await callback.answer("Это время уже занято", show_alert=True)
        return

    await state.update_data(appointment_date=date_str, appointment_time=time_str)
    await state.set_state(OrderCreation.confirming_details)

    label = format_slot_label(date_str, time_str)
    data = await state.get_data()
    total_price = data["service_price"] + data["design_price"]
    if data["design_name"] != "Без дизайна":
        design_line = f"✦ Дизайн: {data['design_name']}"
        if data["design_price"]:
            design_line += f" (+{data['design_price']} ₽)"
    else:
        design_line = "✦ Дизайн: Без дизайна"

    confirm_text = (
        "===== ПРОВЕРЬ ДАННЫЕ =====\n\n"
        "Пожалуйста, внимательно посмотри, всё ли верно:\n\n"
        f"{_promo_note(data)}"
        "ДЕТАЛИ УСЛУГИ\n"
        f"✦ Услуга: {data['service_name']}\n"
        f"{design_line}\n\n"
        f"ИТОГО К ОПЛАТЕ: {total_price} ₽\n\n"
        "-------------------------\n\n"
        "КОНТАКТЫ И ВРЕМЯ\n"
        f"✦ Дата и время: {label}\n"
    )
    await safe_edit(callback.message, confirm_text, reply_markup=order_confirm_keyboard())
    await callback.answer()


@router.callback_query(OrderCreation.choosing_time, F.data == "order:back_to_days")
async def cb_back_to_days(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    # Возвращаемся именно в состояние выбора дня — иначе кнопки дат не сработают.
    await state.set_state(OrderCreation.choosing_day)
    data = await state.get_data()
    offset = data.get("week_offset", 0)
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    occupied = service_occupied_hours(data.get("service_name", ""))
    days = generate_week_days(offset, schedule, blocked, busy, occupied_hours=occupied)
    has_prev = offset > 0

    time_text = _days_message(days)
    await safe_edit(callback.message, time_text, reply_markup=days_keyboard(days, offset, has_prev=has_prev, has_next=True))
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: ввод имени
# ---------------------------------------------------------------------------

@router.message(OrderCreation.entering_name)
async def msg_enter_name(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    name = message.text.strip()
    if not name:
        await _edit_or_answer(message, "Пожалуйста, напиши имя.", reply_markup=cancel_keyboard())
        return
    await state.update_data(client_name=name)
    await state.set_state(OrderCreation.entering_phone)
    phone_text = (
        "===== ТВОИ ДАННЫЕ =====\n\n"
        "Спасибо! Осталось несколько деталей.\n\n"
        "НОМЕР ТЕЛЕФОНА\n"
        "Пожалуйста, введи свой номер телефона для связи:\n\n"
        "-------------------------\n"
    )
    await _edit_or_answer(message, phone_text, reply_markup=cancel_keyboard())


# ---------------------------------------------------------------------------
# Клиент: ввод телефона
# ---------------------------------------------------------------------------

@router.message(OrderCreation.entering_phone, F.text)
async def msg_enter_phone_text(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    phone = message.text.strip()
    if not phone:
        await _edit_or_answer(message, "Пожалуйста, введи телефон.", reply_markup=cancel_keyboard())
        return
    await state.update_data(client_phone=phone)
    await state.set_state(OrderCreation.entering_comment)
    data = await state.get_data()
    comment_text = _comment_prompt(data)
    await _edit_or_answer(message, comment_text, reply_markup=cancel_keyboard())


# ---------------------------------------------------------------------------
# Клиент: комментарий (текст или фото)
# ---------------------------------------------------------------------------

@router.message(OrderCreation.entering_comment, F.photo)
async def msg_enter_comment_photo(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    photo: PhotoSize = message.photo[-1]
    await state.update_data(photo_file_id=photo.file_id)
    await state.set_state(OrderCreation.confirming)
    data = await state.get_data()
    total_price = data["service_price"] + data["design_price"]
    label = format_slot_label(data["appointment_date"], data["appointment_time"])
    comment_text = _comment_prompt(data)
    summary = (
        "===== ПРОВЕРЬ ДАННЫЕ =====\n\n"
        "Пожалуйста, внимательно проверь информацию:\n\n"
        f"{_promo_note(data)}"
        "ДЕТАЛИ УСЛУГИ\n"
        f"✦ Услуга: {data['service_name']}\n"
        f"✦ Дизайн: {data['design_name']}\n\n"
        f"ИТОГО К ОПЛАТЕ: {total_price} ₽\n\n"
        "-------------------------\n\n"
        "КОНТАКТЫ И ВРЕМЯ\n"
        f"✦ Дата и время: {label}\n"
        f"✦ Имя: {data['client_name']}\n"
        f"✦ Телефон: {data['client_phone']}\n"
        f"✦ Пожелания: {data.get('client_comment') or 'Нет'}\n\n"
        "-------------------------\n"
        "Всё верно? Нажми на кнопку ниже для подтверждения."
    )
    await _edit_or_answer(message, comment_text, reply_markup=cancel_keyboard())
    await _edit_or_answer(message, summary, reply_markup=order_confirm_keyboard())


@router.message(OrderCreation.entering_comment, F.text)
async def msg_enter_comment_text(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    text = message.text.strip()
    comment = None if text.lower() in ("нет", "пропустить", "-", "") else text
    await state.update_data(client_comment=comment, photo_file_id=None)
    await state.set_state(OrderCreation.confirming)
    data = await state.get_data()
    total_price = data["service_price"] + data["design_price"]
    label = format_slot_label(data["appointment_date"], data["appointment_time"])
    summary = (
        "===== ПРОВЕРЬ ДАННЫЕ =====\n\n"
        "Пожалуйста, внимательно проверь информацию:\n\n"
        f"{_promo_note(data)}"
        "ДЕТАЛИ УСЛУГИ\n"
        f"✦ Услуга: {data['service_name']}\n"
        f"✦ Дизайн: {data['design_name']}\n\n"
        f"ИТОГО К ОПЛАТЕ: {total_price} ₽\n\n"
        "-------------------------\n\n"
        "КОНТАКТЫ И ВРЕМЯ\n"
        f"✦ Дата и время: {label}\n"
        f"✦ Имя: {data['client_name']}\n"
        f"✦ Телефон: {data['client_phone']}\n"
        f"✦ Пожелания: {comment or 'Нет'}\n\n"
        "-------------------------\n"
        "Всё верно? Нажми на кнопку ниже для подтверждения."
    )
    await _edit_or_answer(message, summary, reply_markup=order_confirm_keyboard())


# ---------------------------------------------------------------------------
# Клиент: подтверждение заказа
# ---------------------------------------------------------------------------

@router.callback_query(OrderCreation.confirming_details, F.data == "order:confirm")
async def cb_confirm_details(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.set_state(OrderCreation.entering_name)
    await safe_edit(callback.message, 
        "===== ТВОИ ДАННЫЕ =====\n\n"
        "ИМЯ\n"
        "Напиши, пожалуйста, как к тебе обращаться:\n\n"
        "-------------------------\n"
    )
    await callback.answer()


@router.callback_query(OrderCreation.confirming, F.data == "order:confirm")
async def cb_confirm(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    if await is_user_blocked(callback.from_user.id):
        await state.clear()
        await callback.answer(
            "✕ Твой аккаунт заблокирован. Создание записей недоступно.",
            show_alert=True,
        )
        return
    data = await state.get_data()
    total_price = data["service_price"] + data["design_price"]

    busy = await get_busy_slots()
    blocked = await get_blocked_slots()
    occupied = service_occupied_hours(data.get("service_name", ""))
    busy_set = {(b["appointment_date"], b["appointment_time"]) for b in busy}
    blocked_set = {(b["appointment_date"], b["appointment_time"]) for b in blocked}
    hour = int(data["appointment_time"].split(":")[0])
    if not slot_is_free(data["appointment_date"], hour, blocked_set, busy_set, occupied):
        await callback.answer("К сожалению, это время уже занято", show_alert=True)
        await state.set_state(OrderCreation.choosing_day)
        schedule = await get_master_schedule()
        days = generate_week_days(data.get("week_offset", 0), schedule, blocked, busy, occupied_hours=occupied)
        time_text = _days_message(days)
        await safe_edit(callback.message, time_text, reply_markup=days_keyboard(days, data.get("week_offset", 0), has_prev=data.get("week_offset", 0) > 0, has_next=True))
        return

    order_id = await add_order(
        user_id=callback.from_user.id,
        username=callback.from_user.username,
        first_name=callback.from_user.first_name,
        service=data["service_name"],
        appointment_date=data["appointment_date"],
        appointment_time=data["appointment_time"],
        price=total_price,
        client_comment=data.get("client_comment"),
        photo_file_id=data.get("photo_file_id"),
        is_promo=data.get("is_promo", 0),
    )

    await upsert_user(callback.from_user.id, callback.from_user.username, callback.from_user.first_name)
    if data.get("client_phone"):
        await set_user_phone(callback.from_user.id, data["client_phone"])

    # Когда процедура закончится — попросим админа подтвердить визит
    await schedule_visit_followups(
        order_id,
        data["appointment_date"],
        data["appointment_time"],
        data["service_name"],
    )

    if gs_service._initialized:
        label = format_slot_label(data["appointment_date"], data["appointment_time"])
        design_emoji = "✓" if data["design_name"] != "Без дизайна" else "✕"
        design_desc = data["design_name"] if data["design_name"] != "Без дизайна" else "-"
        gs_row = gs_service.append_order({
            "appointment_date_time": label,
            "username": f"@{callback.from_user.username}" if callback.from_user.username else "@—",
            "price": total_price,
            "service": data["service_name"],
            "design_has_emoji": design_emoji,
            "design_description": design_desc,
            "client_comment": data.get("client_comment") or "",
            "promo": "🎁 Акция" if data.get("is_promo") else "",
        })
        if gs_row:
            await set_google_sheets_row(order_id, gs_row)

    await sync_schedule_sheet()

    await state.clear()

    label = format_slot_label(data["appointment_date"], data["appointment_time"])
    await safe_edit(callback.message, 
        f"✓ Запись оформлена! Заказ #{order_id}\n\n"
        f"Скоро свяжусь с тобой для подтверждения 💅",
        reply_markup=back_to_menu_keyboard(),
    )
    await callback.answer("Заказ оформлен!")

    try:
        admin_text = (
            f"✦ Новый заказ #{order_id}\n"
            f"Клиент: {callback.from_user.first_name} (@{callback.from_user.username})\n"
            f"Услуга: {data['service_name']} + {data['design_name']}\n"
            f"✦ {label}\n"
            f"✦ {total_price} ₽\n"
            f"✦ Телефон: {data.get('client_phone') or '—'}\n"
        )
        if data.get("is_promo"):
            admin_text = f"🎁 АКЦИЯ «МАНИКЮР-СЮРПРИЗ»\n" + admin_text
        if data.get("client_comment"):
            admin_text += f"✦ Пожелание: {data['client_comment']}\n"
        for admin_id in (ADMIN_IDS or [1643723198]):
            try:
                if data.get("photo_file_id"):
                    await callback.bot.send_photo(
                        admin_id,
                        photo=data["photo_file_id"],
                        caption=admin_text,
                    )
                else:
                    await callback.bot.send_message(admin_id, admin_text)

                if data.get("client_comment"):
                    await callback.bot.send_message(
                        admin_id,
                        f"✦ Пожелание клиента по заказу #{order_id}:\n{data['client_comment']}",
                    )
            except Exception as e:
                log.warning("Не удалось уведомить админа %s: %s", admin_id, e)
    except Exception as e:
        log.exception("Не удалось уведомить админа о новом заказе: %s", e)


@router.callback_query(F.data == "order:cancel")
async def cb_cancel(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.clear()
    await safe_edit(callback.message, 
        "Главное меню:",
        reply_markup=client_main_menu(),
    )
    await callback.answer()


@router.callback_query(F.data == "order:change")
async def cb_change(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.set_state(OrderCreation.choosing_service)
    service_text = (
        "===== ВЫБОР УСЛУГИ =====\n\n"
        "Пожалуйста, выбери, что ты хочешь сделать:\n\n"
        "ОСНОВНЫЕ УСЛУГИ\n"
        "✦ Маникюр без покрытия — 1.000₽\n"
        "✦ Маникюр коротких ногтей — 1.500₽\n"
        "✦ Коррекция наращивания — 2.000₽\n"
        "✦ Наращивание — 2.500₽\n"
        "✦ Снятие покрытия — 500₽\n\n"
        "-------------------------\n"
        "Нажми на кнопку ниже, чтобы выбрать услугу."
    )
    await safe_edit(callback.message, service_text, reply_markup=services_keyboard(SERVICES))
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: мои записи
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "client:my_orders")
async def cb_client_my_orders(callback: CallbackQuery):
    log.info("cb_client_my_orders: user_id=%s is_admin=%s", callback.from_user.id, is_admin(callback.from_user.id))
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    orders = await get_orders(limit=10)
    user_orders = [o for o in orders if o["user_id"] == callback.from_user.id and o["status"] != "done"]
    if not user_orders:
        await safe_edit(callback.message, 
            "У тебя пока нет записей.",
            reply_markup=back_to_menu_keyboard(),
        )
        await callback.answer()
        return
    await safe_edit(callback.message, 
        "Твои записи:",
        reply_markup=my_orders_keyboard(user_orders),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("client:order:"))
async def cb_client_order_detail(callback: CallbackQuery):
    log.info("cb_client_order_detail: user_id=%s callback_data=%s", callback.from_user.id, callback.data)
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    log.info("cb_client_order_detail: order=%s", order)
    if not order or order["user_id"] != callback.from_user.id:
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    status_ru = {"new": "Новый", "confirmed": "Подтверждён", "cancelled": "Отменён", "done": "Завершён"}.get(order["status"], order["status"])
    text = (
        f"Заказ #{order['id']}\n"
        f"✦ {order['service']}\n"
        f"✦ {format_slot_label(order['appointment_date'], order['appointment_time'])}\n"
        f"✦ {order['price']} ₽\n"
        f"Статус: {status_ru}\n"
    )
    if order.get("is_promo"):
        text = "🎁 АКЦИЯ «МАНИКЮР-СЮРПРИЗ»\n\n" + text
    if order.get("client_comment"):
        text += f"✦ Пожелание: {order['client_comment']}\n"
    can_cancel = order["status"] == "new"
    await safe_edit(callback.message, text, reply_markup=order_detail_keyboard(order_id, can_cancel=can_cancel))
    await callback.answer()


@router.callback_query(F.data == "client:back_to_menu")
async def cb_client_back_to_menu(callback: CallbackQuery, state: FSMContext):
    log.info("cb_client_back_to_menu: user_id=%s is_admin=%s", callback.from_user.id, is_admin(callback.from_user.id))
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.clear()
    await safe_edit(callback.message, 
        "Главное меню:",
        reply_markup=client_main_menu(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("client:cancel_order:"))
async def cb_client_cancel_order(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order or order["user_id"] != callback.from_user.id:
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    if order["status"] != "new":
        await callback.answer("Этот заказ нельзя отменить", show_alert=True)
        return

    if gs_service._initialized:
        label = format_slot_label(order["appointment_date"], order["appointment_time"])
        deleted = gs_service.delete_order_row(label)
        if not deleted:
            log.warning("Строка заказа #%s не найдена в таблице для удаления", order_id)

    success = await cancel_order(order_id, callback.from_user.id)
    if not success:
        await callback.answer("Не удалось отменить заказ", show_alert=True)
        return
    await sync_schedule_sheet()

    # Уведомляем всех админов об отмене записи клиентом
    admin_text = (
        f"✕ Заказ #{order_id} отменён клиентом\n"
        f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
        f"Услуга: {order['service']}\n"
        f"✦ {format_slot_label(order['appointment_date'], order['appointment_time'])}\n"
        f"✦ {order['price']} ₽\n"
    )
    if order.get("client_comment"):
        admin_text += f"✦ Пожелание: {order['client_comment']}\n"

    admin_ids = ADMIN_IDS if ADMIN_IDS else [1643723198]
    for admin_id in admin_ids:
        try:
            await callback.bot.send_message(admin_id, admin_text)
        except Exception as e:
            log.exception("Не удалось уведомить админа %s об отмене заказа: %s", admin_id, e)

    await state.clear()
    await safe_edit(callback.message, 
        f"✕ Заказ #{order_id} отменён.\n\n"
        f"Ты можешь создать новую запись в любое время.",
        reply_markup=back_to_menu_keyboard(),
    )
    await callback.answer("Заказ отменён")


# ---------------------------------------------------------------------------
# Клиент: чат — любое текстовое сообщение вне FSM пересылается админу
# ---------------------------------------------------------------------------

@router.message(IsNotAdminFilter(), F.text)
async def msg_client_chat(message: Message, state: FSMContext):
    current_state = await state.get_state()
    if current_state:
        return

    # Ответ клиента на вопрос «как ноготки» после визита — передаём админам
    pending_feedback = await get_pending_nail_feedback(message.from_user.id)
    if pending_feedback:
        await mark_nail_feedback_answered(pending_feedback["id"])
        order = await get_order(pending_feedback["order_id"])
        reply = (
            f"✦ Ответ клиента о состоянии ногтей\n"
            f"Клиент: @{message.from_user.username or message.from_user.id}\n"
        )
        if order:
            reply += (
                f"Заказ #{order['id']}\n"
                f"Услуга: {order['service']}\n"
                f"✦ {format_slot_label(order['appointment_date'], order['appointment_time'])}\n"
            )
        reply += f"\n{message.text}"
        for admin_id in (ADMIN_IDS or [1643723198]):
            try:
                await message.bot.send_message(admin_id, reply)
            except Exception as e:
                log.warning("Не удалось передать ответ клиента админу %s: %s", admin_id, e)
        await message.answer(
            "Спасибо, что поделилась! Передала всё мастеру 💅",
            reply_markup=client_main_menu(),
        )
        return

    orders = await get_orders(limit=5)
    user_orders = [o for o in orders if o["user_id"] == message.from_user.id and o["status"] != "done"]
    target_order = user_orders[0] if user_orders else None

    if target_order:
        await add_order_message(
            order_id=target_order["id"],
            sender_type="client",
            sender_id=message.from_user.id,
            message_text=message.text,
        )
        try:
            for admin_id in (ADMIN_IDS or [1643723198]):
                try:
                    await message.bot.send_message(
                        admin_id,
                        f"✦ Сообщение от клиента @{message.from_user.username or message.from_user.id}\n"
                        f"Заказ #{target_order['id']}:\n{message.text}",
                    )
                except Exception as e:
                    log.warning("Не удалось переслать сообщение админу %s: %s", admin_id, e)
        except Exception as e:
            log.exception("Не удалось переслать сообщение админу: %s", e)
    else:
        await message.answer(
            "У тебя нет активных заказов. Создай запись через кнопку ✦ Записаться.",
            reply_markup=client_main_menu(),
        )
