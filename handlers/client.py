import logging
import re
from datetime import datetime

from aiogram import Router, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, PhotoSize, ReplyKeyboardRemove

from config import (
    BOT_TOKEN, is_admin, GOOGLE_SHEETS_ID, DEFAULT_MASTER_SCHEDULE, ADMIN_IDS,
    LAST_BOOKING_HOUR, service_occupied_hours, MASTER_TG_URL,
)
from database import (
    upsert_user, add_order, get_order, get_orders, get_order_messages,
    add_order_message, get_user, set_user_phone, set_google_sheets_row,
    cancel_order,
    init_master_schedule, get_master_schedule, get_blocked_slots, get_busy_slots,
    update_master_schedule, is_user_blocked, has_active_orders,
    get_pending_nail_feedback, mark_nail_feedback_answered,
    add_followup, get_followup,
)
from services.google_sheets import gs_service
from services.schedule_sheet import sync_schedule_sheet
from services.followups import schedule_visit_followups, sync_followups_sheet
from services.notify import notify_admins
from keyboards.client import (
    client_main_menu, services_keyboard, designs_keyboard,
    generate_week_days, days_keyboard, times_keyboard, slot_is_free,
    order_confirm_keyboard, my_orders_keyboard, order_detail_keyboard,
    cancel_keyboard, comment_keyboard, name_keyboard, phone_keyboard,
    back_to_menu_keyboard, promo_keyboard,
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
            "Выбери свободную дату"
        )
    return (
        "===== ДАТА И ВРЕМЯ =====\n\n"
        "На этой неделе свободных дат нет\n\n"
        "Перейди на следующую неделю кнопкой ниже"
    )


# ---------------------------------------------------------------------------
# Тексты главного меню и помощи
# ---------------------------------------------------------------------------

PRICE_LINES = (
    "УСЛУГИ И ЦЕНЫ\n"
    "Маникюр без покрытия — 1.000 ₽\n"
    "Маникюр коротких ногтей — 1.500 ₽\n"
    "Коррекция наращивания — 2.000 ₽\n"
    "Наращивание — 2.500 ₽\n"
    "Снятие покрытия — 500 ₽\n"
    "Простой дизайн — +500 ₽\n"
    "Сложный дизайн — +1.000 ₽"
)

SERVICE_CHOICE_TEXT = "===== ВЫБОР УСЛУГИ =====\n\nВыбери услугу кнопкой ниже"
DESIGN_CHOICE_TEXT = "===== ВЫБОР ДИЗАЙНА =====\n\nВыбери дизайн кнопкой ниже"


def _main_menu_text(has_orders: bool = True) -> str:
    lines = [
        "===== ГЛАВНОЕ МЕНЮ =====",
        "",
        "✦ Записаться — новая запись на маникюр",
        "🎁 Акции — маникюр-сюрприз по специальной цене",
    ]
    if has_orders:
        lines.append("✦ Мои записи — твои текущие записи")
    lines += [
        "✦ Обо мне — обо мне и моём подходе",
        "✦ Помощь — уход за ногтями и ответы на вопросы",
        "",
        PRICE_LINES,
    ]
    return "\n".join(lines)


HELP_TEXT = (
    "===== ПОМОЩЬ =====\n\n"
    "1. Уход за ногтями\n"
    "• Первые 2 часа не мочи руки и не распаривай ногти\n"
    "• Мой посуду и делай уборку в перчатках\n"
    "• Не открывай ногтями банки и не используй их как инструмент\n"
    "• Каждый день увлажняй кутикулу маслом\n"
    "• При сколе не снимай покрытие сама — напиши мне\n"
    "• На коррекцию записывайся раз в 3–4 недели\n\n"
    "2. Не могу записаться\n"
    f"Напиши мне в Telegram: {MASTER_TG_URL}"
)


def _normalize_phone(raw: str) -> str | None:
    """Приводит российский номер к виду +7 (999) 123-45-67."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in "78":
        digits = digits[1:]
    if len(digits) != 10:
        return None
    return f"+7 ({digits[:3]}) {digits[3:6]}-{digits[6:8]}-{digits[8:10]}"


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
            "КОММЕНТАРИЙ\n"
            "Перечисли 3 вещи, которые точно не хочешь видеть на ногтях\n"
            "(например: «без страз», «не красный», «без геометрии»)\n\n"
            "Если пожеланий нет — нажми «Пропустить»"
        )
    return (
        "===== ТВОИ ДАННЫЕ =====\n\n"
        "КОММЕНТАРИЙ\n"
        "Укажи пожелания к маникюру или пришли ссылку либо фото\n\n"
        "Если пожеланий нет — нажми «Пропустить»"
    )


def _summary_text(data: dict) -> str:
    """Экран проверки данных перед созданием записи."""
    total_price = data["service_price"] + data["design_price"]
    label = format_slot_label(data["appointment_date"], data["appointment_time"])
    return (
        "===== ПРОВЕРЬ ДАННЫЕ =====\n\n"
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
        "Всё верно? Подтверди запись кнопкой ниже"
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
    "✦ Длину и форму ты выбираешь сама\n"
    "✦ Пишешь 3 вещи, которые точно не хочешь видеть на ногтях "
    "(например: «без страз», «не красный», «без геометрии»)\n"
    "✦ Остальное — дизайн, цвет, декор — я придумываю сама под твой стиль\n\n"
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


async def _show_days(callback: CallbackQuery, state: FSMContext, offset: int = 0):
    """Показывает выбор дня с учётом длительности выбранной услуги."""
    schedule = await get_master_schedule()
    blocked = await get_blocked_slots()
    busy = await get_busy_slots()
    data = await state.get_data()
    occupied = service_occupied_hours(data.get("service_name", ""))
    days = generate_week_days(offset, schedule, blocked, busy, occupied_hours=occupied)
    await safe_edit(
        callback.message,
        _days_message(days),
        reply_markup=days_keyboard(days, offset, has_prev=offset > 0, has_next=True),
    )


PHONE_PROMPT = (
    "===== ТВОИ ДАННЫЕ =====\n\n"
    "НОМЕР ТЕЛЕФОНА\n"
    "Укажи номер телефона для связи или нажми «Поделиться контактом»\n\n"
    "Формат: +7 (999) 123-45-67"
)

PHONE_HINT = "Или поделись контактом Telegram 👇"

CANCEL_BUTTON_TEXT = "✕ Отмена — в главное меню"


async def _ask_for_phone(message: Message) -> None:
    """Шаг телефона: текст с отменой и reply-кнопка «Поделиться контактом»."""
    await _edit_or_answer(message, PHONE_PROMPT, reply_markup=cancel_keyboard())
    await message.answer(PHONE_HINT, reply_markup=phone_keyboard())


async def _ask_for_comment(message: Message, data: dict) -> None:
    """Убирает reply-клавиатуру телефона и показывает шаг комментария.

    Telegram не даёт прикрепить inline-кнопки к сообщению, отправленному
    с ReplyKeyboardRemove, поэтому сначала отдельным сообщением скрываем
    reply-клавиатуру, а затем показываем вопрос уже с inline-кнопками.
    """
    await message.answer("✓ Номер сохранён", reply_markup=ReplyKeyboardRemove())
    await message.answer(_comment_prompt(data), reply_markup=comment_keyboard())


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
        has_orders = await has_active_orders(message.from_user.id)
        await message.answer(
            _main_menu_text(has_orders),
            reply_markup=client_main_menu(has_orders),
        )


@router.message(Command("help"))
async def cmd_help(message: Message):
    if is_admin(message.from_user.id):
        await message.answer("Админ-панель: ✦ Заказы, ✦ Расписание, ✦ Настройки")
        return
    await message.answer(HELP_TEXT, reply_markup=back_to_menu_keyboard())


@router.callback_query(F.data == "client:help")
async def cb_client_help(callback: CallbackQuery):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await safe_edit(callback.message, HELP_TEXT, reply_markup=back_to_menu_keyboard())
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

    await _show_days(callback, state, 0)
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
    await safe_edit(callback.message, SERVICE_CHOICE_TEXT, reply_markup=services_keyboard(SERVICES))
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

    # Маникюр без покрытия — дизайн не нужен, сразу к выбору даты
    if service["name"] == "Маникюр без покрытия":
        await state.set_state(OrderCreation.choosing_day)
        await _show_days(callback, state, 0)
        await callback.answer()
        return

    await state.set_state(OrderCreation.choosing_design)
    await safe_edit(callback.message, DESIGN_CHOICE_TEXT, reply_markup=designs_keyboard())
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

    await _show_days(callback, state, 0)
    await callback.answer()


@router.callback_query(OrderCreation.choosing_service, F.data == "order:back_to_services")
async def cb_back_to_services(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.set_state(OrderCreation.choosing_service)
    await safe_edit(callback.message, SERVICE_CHOICE_TEXT, reply_markup=services_keyboard(SERVICES))
    await callback.answer()


@router.callback_query(OrderCreation.choosing_design, F.data == "order:back_to_services")
async def cb_back_to_services_from_design(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.set_state(OrderCreation.choosing_service)
    await safe_edit(callback.message, SERVICE_CHOICE_TEXT, reply_markup=services_keyboard(SERVICES))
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
    await _show_days(callback, state, offset)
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

    time_text = "===== ДАТА И ВРЕМЯ =====\n\nВыбери свободное время"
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
        f"{_promo_note(data)}"
        "ДЕТАЛИ УСЛУГИ\n"
        f"✦ Услуга: {data['service_name']}\n"
        f"{design_line}\n\n"
        f"ИТОГО К ОПЛАТЕ: {total_price} ₽\n\n"
        "-------------------------\n\n"
        "КОНТАКТЫ И ВРЕМЯ\n"
        f"✦ Дата и время: {label}\n\n"
        "Всё верно? Подтверди запись кнопкой ниже"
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
    await _show_days(callback, state, offset)
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: ввод имени
# ---------------------------------------------------------------------------

@router.message(OrderCreation.entering_name)
async def msg_enter_name(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    name = message.text.strip() if message.text else ""
    if not name:
        await _edit_or_answer(message, "Укажи имя", reply_markup=name_keyboard())
        return
    await state.update_data(client_name=name)
    await state.set_state(OrderCreation.entering_phone)
    await _ask_for_phone(message)


@router.callback_query(OrderCreation.entering_name, F.data == "order:skip_name")
async def cb_skip_name(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    name = (callback.from_user.first_name or "").strip() or "Клиент"
    await state.update_data(client_name=name)
    await state.set_state(OrderCreation.entering_phone)
    await _ask_for_phone(callback.message)
    await callback.answer()


# ---------------------------------------------------------------------------
# Клиент: ввод телефона
# ---------------------------------------------------------------------------

@router.message(OrderCreation.entering_phone, F.contact)
async def msg_enter_phone_contact(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    phone = _normalize_phone(message.contact.phone_number or "")
    if not phone:
        await message.answer(
            "Укажи номер в формате +7 (999) 123-45-67",
            reply_markup=phone_keyboard(),
        )
        return
    await state.update_data(client_phone=phone)
    await state.set_state(OrderCreation.entering_comment)
    data = await state.get_data()
    await _ask_for_comment(message, data)


@router.message(OrderCreation.entering_phone, F.text)
async def msg_enter_phone_text(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    if message.text.strip() == CANCEL_BUTTON_TEXT:
        await state.clear()
        has_orders = await has_active_orders(message.from_user.id)
        await message.answer("Возвращаю в главное меню", reply_markup=ReplyKeyboardRemove())
        await message.answer(
            _main_menu_text(has_orders),
            reply_markup=client_main_menu(has_orders),
        )
        return
    phone = _normalize_phone(message.text)
    if not phone:
        await message.answer(
            "Укажи номер в формате +7 (999) 123-45-67",
            reply_markup=phone_keyboard(),
        )
        return
    await state.update_data(client_phone=phone)
    await state.set_state(OrderCreation.entering_comment)
    data = await state.get_data()
    await _ask_for_comment(message, data)


# ---------------------------------------------------------------------------
# Клиент: комментарий (текст или фото)
# ---------------------------------------------------------------------------

@router.message(OrderCreation.entering_comment, F.photo)
async def msg_enter_comment_photo(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    photo: PhotoSize = message.photo[-1]
    await state.update_data(photo_file_id=photo.file_id, client_comment=None)
    await state.set_state(OrderCreation.confirming)
    data = await state.get_data()
    await _edit_or_answer(message, _summary_text(data), reply_markup=order_confirm_keyboard())


@router.message(OrderCreation.entering_comment, F.text)
async def msg_enter_comment_text(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        return
    text = message.text.strip()
    comment = None if text.lower() in ("нет", "пропустить", "-", "") else text
    await state.update_data(client_comment=comment, photo_file_id=None)
    await state.set_state(OrderCreation.confirming)
    data = await state.get_data()
    await _edit_or_answer(message, _summary_text(data), reply_markup=order_confirm_keyboard())


@router.callback_query(OrderCreation.entering_comment, F.data == "order:skip_comment")
async def cb_skip_comment(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.update_data(client_comment=None, photo_file_id=None)
    await state.set_state(OrderCreation.confirming)
    data = await state.get_data()
    await safe_edit(callback.message, _summary_text(data), reply_markup=order_confirm_keyboard())
    await callback.answer()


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
        "Укажи, как к тебе обращаться\n\n"
        "Можно пропустить — возьму имя из Telegram",
        reply_markup=name_keyboard(),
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
        first_name=data.get("client_name") or callback.from_user.first_name,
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
        f"✓ Запись оформлена, заказ #{order_id}\n\n"
        f"Скоро свяжусь с тобой для подтверждения 💅",
        reply_markup=back_to_menu_keyboard(),
    )
    await callback.answer("Заказ оформлен!")

    try:
        service_line = data['service_name']
        if data.get('design_name') and data['design_name'] != "Без дизайна":
            service_line += f" + {data['design_name']}"
        client_name = data.get("client_name") or callback.from_user.first_name or "—"
        username = f"@{callback.from_user.username}" if callback.from_user.username else "—"
        admin_text = (
            f"✦ Новая запись #{order_id}\n\n"
            f"Имя: {client_name}\n"
            f"Юзернейм: {username}\n"
            f"Телефон: {data.get('client_phone') or '—'}\n"
            f"Услуга: {service_line}\n"
            f"Дата: {label}\n"
            f"Цена: {total_price} ₽\n"
        )
        if data.get("client_comment"):
            admin_text += f"Пожелание: {data['client_comment']}\n"
        if data.get("is_promo"):
            admin_text = "🎁 АКЦИЯ «МАНИКЮР-СЮРПРИЗ»\n" + admin_text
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
    has_orders = await has_active_orders(callback.from_user.id)
    await safe_edit(callback.message, _main_menu_text(has_orders),
                    reply_markup=client_main_menu(has_orders))
    await callback.answer()


@router.callback_query(F.data == "order:change")
async def cb_change(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    await state.set_state(OrderCreation.choosing_service)
    await safe_edit(callback.message, SERVICE_CHOICE_TEXT, reply_markup=services_keyboard(SERVICES))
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
            "У тебя пока нет записей",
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
    has_orders = await has_active_orders(callback.from_user.id)
    await safe_edit(callback.message, _main_menu_text(has_orders),
                    reply_markup=client_main_menu(has_orders))
    await callback.answer()


@router.callback_query(F.data.startswith("day:come:"))
async def cb_day_come(callback: CallbackQuery, state: FSMContext):
    """Клиент нажал «Приду» под напоминанием за сутки."""
    if is_admin(callback.from_user.id):
        await callback.answer("Неизвестная команда", show_alert=True)
        return
    order_id = int(callback.data.split(":")[2])
    order = await get_order(order_id)
    if not order or order["user_id"] != callback.from_user.id:
        await callback.answer("Заказ не найден", show_alert=True)
        return
    if order["status"] == "cancelled":
        await callback.answer("Эта запись уже отменена", show_alert=True)
        return

    already = await get_followup(order_id, "client_confirmed")
    if already and already["status"] == "done":
        await callback.answer("Ты уже подтвердила ✓")
        return

    await add_followup(order_id, "client_confirmed", datetime.now(), status="done")

    admin_text = (
        f"✓ Клиент подтвердил визит\n\n"
        f"Заказ #{order_id}\n"
        f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
        f"Телефон: {order.get('client_phone') or '—'}\n"
        f"✦ {format_slot_label(order['appointment_date'], order['appointment_time'])}\n"
    )
    await notify_admins(callback.bot, admin_text)

    try:
        await sync_followups_sheet()
    except Exception as e:
        log.exception("Не удалось синхронизировать напоминания после подтверждения #%s: %s", order_id, e)

    await safe_edit(
        callback.message,
        (callback.message.text or "") + "\n\n✓ Жду тебя, до встречи 💕",
        reply_markup=None,
    )
    await callback.answer("Жду тебя ✓")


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
    if order["status"] in ("done", "cancelled"):
        await callback.answer("Этот заказ нельзя отменить", show_alert=True)
        return

    # 1. Убираем строку из таблицы заказов (сбой Google не должен мешать отмене)
    if gs_service._initialized:
        try:
            label = format_slot_label(order["appointment_date"], order["appointment_time"])
            if not gs_service.delete_order_row(label):
                log.warning("Строка заказа #%s не найдена в таблице для удаления", order_id)
        except Exception as e:
            log.exception("Не удалось удалить строку заказа #%s из таблицы: %s", order_id, e)

    # 2. Удаляем заказ из бота
    success = await cancel_order(order_id, callback.from_user.id)
    if not success:
        await callback.answer("Не удалось отменить заказ", show_alert=True)
        return
    log.info("Клиент %s отменил заказ #%s", callback.from_user.id, order_id)

    # 3. Сразу уведомляем админов — до любых операций с Google, чтобы
    #    сбой синхронизации расписания не «съел» уведомление.
    admin_text = (
        f"✕ Заказ #{order_id} отменён клиентом\n"
        f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
        f"Услуга: {order['service']}\n"
        f"✦ {format_slot_label(order['appointment_date'], order['appointment_time'])}\n"
        f"✦ {order['price']} ₽\n"
    )
    if order.get("client_comment"):
        admin_text += f"✦ Пожелание: {order['client_comment']}\n"

    await notify_admins(callback.bot, admin_text)

    # 4. Освобождаем слот в таблице расписания
    try:
        await sync_schedule_sheet()
    except Exception as e:
        log.exception("Не удалось синхронизировать расписание после отмены #%s: %s", order_id, e)

    await state.clear()
    await safe_edit(callback.message, 
        f"✕ Заказ #{order_id} отменён\n\n"
        f"Ты можешь создать новую запись в любое время",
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
            reply_markup=client_main_menu(await has_active_orders(message.from_user.id)),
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
            "У тебя нет активных заказов. Создай запись через кнопку ✦ Записаться",
            reply_markup=client_main_menu(False),
        )
