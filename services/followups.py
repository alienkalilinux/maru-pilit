"""Напоминания после записи.

0. За сутки до визита клиенту приходит напоминание со временем и адресом.
1. Когда процедура закончилась (начало + длительность), админу приходит
   сообщение с кнопками «Запись прошла» / «Клиент не пришёл».
2. Если админ подтвердил визит — через неделю клиенту уходит вопрос
   о состоянии ногтей (ответ пересылается админам), а через три недели —
   напоминание записаться снова.

Все сроки хранятся в SQLite, поэтому напоминания не теряются при
перезапуске или засыпании сервиса.
"""
import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot

from config import ADMIN_IDS, SERVICE_DURATIONS
from database import (
    add_followup,
    add_nail_feedback,
    get_all_orders,
    get_due_followups,
    get_followup,
    get_followups_with_slots,
    get_order,
    get_order_by_slot,
    get_pending_nail_feedback,
    get_sent_confirm_older_than,
    get_user_id_by_username,
    is_user_blocked,
    set_followup_status,
    set_order_user_id,
)
from keyboards.admin import admin_visit_confirm_keyboard
from keyboards.client import client_main_menu, format_slot_label, day_before_keyboard
from services.google_sheets import gs_service

log = logging.getLogger(__name__)

# Если админ так и не нажал кнопку подтверждения — через столько дней
# считаем подтверждение неактуальным и прекращаем ждать.
CONFIRM_EXPIRE_DAYS = 7

# Напоминание клиенту за сутки до визита
ADDRESS_TEXT = (
    "метро Отрадное, ул. Декабристов 29, подъезд 3 "
    "(домофон 138#3800), этаж 4, квартира 112"
)


def _parse_slot(date_str: str, time_str: str) -> datetime | None:
    try:
        return datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return None


_last_synced_signature = None


async def sync_followups_sheet() -> None:
    """Складывает напоминания в скрытую вкладку таблицы (переживают сброс SQLite)."""
    global _last_synced_signature
    if not gs_service._initialized:
        return
    try:
        rows = await get_followups_with_slots()
        signature = tuple(
            (r["appointment_date"], r["appointment_time"], r["stage"], r["due_at"], r["status"], r.get("user_id"))
            for r in rows
        )
        if signature == _last_synced_signature:
            return
        await asyncio.to_thread(gs_service.sync_followups, rows)
        _last_synced_signature = signature
    except Exception as e:
        log.exception("Не удалось сохранить напоминания в таблицу: %s", e)


async def restore_followups_from_sheet() -> int:
    """Восстанавливает напоминания из скрытой вкладки после перезапуска."""
    if not gs_service._initialized:
        return 0
    try:
        rows = await asyncio.to_thread(gs_service.load_followups)
    except Exception as e:
        log.exception("Не удалось прочитать напоминания из таблицы: %s", e)
        return 0

    restored = 0
    for r in rows:
        order = await get_order_by_slot(r["date"], r["time"])
        if not order:
            continue
        # Telegram ID клиента теряется вместе с SQLite — восстанавливаем из вкладки
        if not order.get("user_id"):
            uid = r.get("user_id") or 0
            if not uid and order.get("username"):
                uid = await get_user_id_by_username(order["username"]) or 0
            if uid:
                await set_order_user_id(order["id"], uid)
                order["user_id"] = uid
        if await get_followup(order["id"], r["stage"]):
            continue
        try:
            due = datetime.strptime(r["due_at"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        await add_followup(order["id"], r["stage"], due, status=r["status"])
        # Если недельный вопрос уже отправлен — восстанавливаем ожидание ответа,
        # чтобы ответ клиента снова пересылался админам.
        if r["stage"] == "week_check" and r["status"] == "sent":
            if not await get_pending_nail_feedback(order["user_id"]):
                await add_nail_feedback(order["id"], order["user_id"])
        restored += 1
    if restored:
        log.info("Восстановлено напоминаний из таблицы: %d", restored)
    return restored


async def schedule_visit_followups(order_id: int, appointment_date: str,
                                   appointment_time: str, service: str) -> None:
    """Планирует напоминание за сутки и подтверждение визита после процедуры."""
    start = _parse_slot(appointment_date, appointment_time)
    if not start:
        return
    duration = SERVICE_DURATIONS.get(service, 1)
    # За сутки до визита — только если запись сделана заранее,
    # иначе клиент получил бы «завтра» про сегодняшний визит.
    day_before = start - timedelta(days=1)
    if day_before > datetime.now():
        await add_followup(order_id, "day_before", day_before)
    await add_followup(order_id, "confirm", start + timedelta(hours=duration))
    await sync_followups_sheet()


async def schedule_after_visit(order_id: int, appointment_date: str,
                               appointment_time: str) -> None:
    """После подтверждённого визита — вопрос через неделю и напоминание через 3."""
    start = _parse_slot(appointment_date, appointment_time)
    if not start:
        return
    # Отсчитываем от момента подтверждения (но не раньше самой записи)
    base = max(start, datetime.now())
    await add_followup(order_id, "week_check", base + timedelta(days=7))
    await add_followup(order_id, "month_reminder", base + timedelta(days=21))
    await sync_followups_sheet()


async def rebuild_followups() -> None:
    """Восстанавливает напоминания после перезапуска/потери SQLite.

    Если для заказа нет ни одного напоминания, создаём подтверждение визита.
    Старые записи (старше CONFIRM_EXPIRE_DAYS) не трогаем, чтобы не слать
    админу пачку сообщений о давно прошедших визитах.
    """
    now = datetime.now()
    try:
        orders = await get_all_orders()
    except Exception as e:
        log.warning("Не удалось прочитать заказы для восстановления напоминаний: %s", e)
        return

    restored = 0
    for order in orders:
        if order.get("status") == "cancelled":
            continue
        start = _parse_slot(order.get("appointment_date"), order.get("appointment_time"))
        if not start:
            continue
        if start < now - timedelta(days=CONFIRM_EXPIRE_DAYS):
            continue
        if not await get_followup(order["id"], "confirm"):
            duration = SERVICE_DURATIONS.get(order.get("service", ""), 1)
            due = start + timedelta(hours=duration)
            await add_followup(order["id"], "confirm", due)
            restored += 1
        # Будущим визитам — напоминание за сутки с адресом
        day_before = start - timedelta(days=1)
        if (
            day_before > now
            and order.get("user_id")
            and not await get_followup(order["id"], "day_before")
        ):
            await add_followup(order["id"], "day_before", day_before)
    if restored:
        log.info("Восстановлено напоминаний о визите: %d", restored)
    await sync_followups_sheet()


async def _send_to_admins(bot: Bot, text: str, reply_markup=None) -> None:
    for admin_id in (ADMIN_IDS or [1643723198]):
        try:
            await bot.send_message(admin_id, text, reply_markup=reply_markup)
        except Exception as e:
            log.warning("Не удалось отправить напоминание админу %s: %s", admin_id, e)


async def _process_day_before(bot: Bot, followup: dict) -> None:
    order = await get_order(followup["order_id"])
    if not order or order.get("status") == "cancelled":
        await set_followup_status(followup["order_id"], "day_before", "skipped")
        return
    if not order.get("user_id"):
        log.warning("Напоминание за сутки #%s пропущено: неизвестен Telegram ID клиента", order["id"])
        await set_followup_status(followup["order_id"], "day_before", "skipped")
        return
    if await is_user_blocked(order["user_id"]):
        await set_followup_status(followup["order_id"], "day_before", "skipped")
        return

    # Если визит уже наступил (напоминание запоздало) — не пишем «завтра»
    start = _parse_slot(order["appointment_date"], order["appointment_time"])
    if not start or start.date() <= datetime.now().date():
        await set_followup_status(order["id"], "day_before", "skipped")
        return

    text = (
        "приветик! 🤍\n"
        f"ты записана завтра в {order['appointment_time']} на ноготочки 💕\n\n"
        "адрес:\n"
        f"{ADDRESS_TEXT}"
    )
    try:
        await bot.send_message(
            order["user_id"], text,
            reply_markup=day_before_keyboard(order["id"]),
        )
        await set_followup_status(order["id"], "day_before", "sent")
    except Exception as e:
        log.warning("Не удалось отправить напоминание за сутки клиенту %s: %s", order["user_id"], e)


async def _process_confirm(bot: Bot, followup: dict) -> None:
    order = await get_order(followup["order_id"])
    if not order:
        await set_followup_status(followup["order_id"], "confirm", "skipped")
        return

    label = format_slot_label(order["appointment_date"], order["appointment_time"])
    text = (
        f"✦ Запись прошла?\n\n"
        f"Заказ #{order['id']}\n"
        f"Клиент: {order['first_name'] or '—'} (@{order['username'] or '—'})\n"
        f"Услуга: {order['service']}\n"
        f"✦ {label}\n\n"
        f"Подтверди, что запись состоялась — тогда я напомню клиенту "
        f"узнать, как ноготки, и позову на обновление."
    )
    await _send_to_admins(bot, text, reply_markup=admin_visit_confirm_keyboard(order["id"]))
    await set_followup_status(order["id"], "confirm", "sent")


async def _process_week_check(bot: Bot, followup: dict) -> None:
    order = await get_order(followup["order_id"])
    if not order:
        await set_followup_status(followup["order_id"], "week_check", "done")
        return
    if await is_user_blocked(order["user_id"]):
        await set_followup_status(order["order_id"], "week_check", "skipped")
        return
    if not order.get("user_id"):
        log.warning("Недельное напоминание #%s пропущено: неизвестен Telegram ID клиента", order["id"])
        await set_followup_status(order["order_id"], "week_check", "skipped")
        return

    text = (
        "привет!🤍\n"
        "решила поинтересоваться, как поживают твои ноготочки? прошла ровно неделя "
        "с нашего маникюра, и мой гарантийный срок как раз подошел к концу)\n"
        "хочется убедиться, что всё держится идеально и радует глаз🤍"
    )
    try:
        await bot.send_message(order["user_id"], text)
        await add_nail_feedback(order["id"], order["user_id"])
        await set_followup_status(order["id"], "week_check", "sent")
    except Exception as e:
        log.warning("Не удалось отправить вопрос клиенту %s: %s", order["user_id"], e)


async def _process_month_reminder(bot: Bot, followup: dict) -> None:
    order = await get_order(followup["order_id"])
    if not order:
        await set_followup_status(followup["order_id"], "month_reminder", "done")
        return
    if await is_user_blocked(order["user_id"]):
        await set_followup_status(order["order_id"], "month_reminder", "skipped")
        return
    if not order.get("user_id"):
        log.warning("Напоминание через 3 недели #%s пропущено: неизвестен Telegram ID клиента", order["id"])
        await set_followup_status(order["order_id"], "month_reminder", "skipped")
        return

    text = (
        "привет!🤍\n"
        "как поживают твои ноготочки? прошло уже три недели с нашего маникюра- "
        "самое время подумать об обновлении)"
    )
    try:
        await bot.send_message(order["user_id"], text, reply_markup=client_main_menu())
        await set_followup_status(order["id"], "month_reminder", "done")
    except Exception as e:
        log.warning("Не удалось отправить напоминание клиенту %s: %s", order["user_id"], e)


async def process_due_followups(bot: Bot) -> int:
    """Выполняет все напоминания, срок которых наступил."""
    now = datetime.now()

    # Не ждём вечно, пока админ нажмёт кнопку подтверждения
    stale = await get_sent_confirm_older_than(now - timedelta(days=CONFIRM_EXPIRE_DAYS))
    for followup in stale:
        await set_followup_status(followup["order_id"], "confirm", "skipped")

    followups = await get_due_followups(now)
    for followup in followups:
        stage = followup["stage"]
        try:
            if stage == "day_before":
                await _process_day_before(bot, followup)
            elif stage == "confirm":
                await _process_confirm(bot, followup)
            elif stage == "week_check":
                await _process_week_check(bot, followup)
            elif stage == "month_reminder":
                await _process_month_reminder(bot, followup)
            else:
                await set_followup_status(followup["order_id"], stage, "skipped")
        except Exception as e:
            log.exception("Ошибка напоминания %s по заказу %s: %s", stage, followup["order_id"], e)
    await sync_followups_sheet()
    return len(followups)


async def followups_loop(bot: Bot, interval_seconds: int = 60) -> None:
    """Фоновая проверка напоминаний (раз в минуту)."""
    await asyncio.sleep(15)
    while True:
        try:
            count = await process_due_followups(bot)
            if count:
                log.info("Обработано напоминаний: %d", count)
        except Exception as e:
            log.exception("Ошибка в цикле напоминаний: %s", e)
        await asyncio.sleep(interval_seconds)
