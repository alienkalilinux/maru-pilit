"""Напоминания после записи.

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
    get_order,
    get_sent_confirm_older_than,
    is_user_blocked,
    set_followup_status,
)
from keyboards.admin import admin_visit_confirm_keyboard
from keyboards.client import client_main_menu, format_slot_label

log = logging.getLogger(__name__)

# Если админ так и не нажал кнопку подтверждения — через столько дней
# считаем подтверждение неактуальным и прекращаем ждать.
CONFIRM_EXPIRE_DAYS = 7


def _parse_slot(date_str: str, time_str: str) -> datetime | None:
    try:
        return datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return None


async def schedule_visit_followups(order_id: int, appointment_date: str,
                                   appointment_time: str, service: str) -> None:
    """Планирует подтверждение визита сразу после окончания процедуры."""
    start = _parse_slot(appointment_date, appointment_time)
    if not start:
        return
    duration = SERVICE_DURATIONS.get(service, 1)
    await add_followup(order_id, "confirm", start + timedelta(hours=duration))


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
        if await get_followup(order["id"], "confirm"):
            continue
        duration = SERVICE_DURATIONS.get(order.get("service", ""), 1)
        due = start + timedelta(hours=duration)
        await add_followup(order["id"], "confirm", due)
        restored += 1
    if restored:
        log.info("Восстановлено напоминаний о визите: %d", restored)


async def _send_to_admins(bot: Bot, text: str, reply_markup=None) -> None:
    for admin_id in (ADMIN_IDS or [1643723198]):
        try:
            await bot.send_message(admin_id, text, reply_markup=reply_markup)
        except Exception as e:
            log.warning("Не удалось отправить напоминание админу %s: %s", admin_id, e)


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
        f"Подтверди, пожалуйста, что запись состоялась — тогда я напомню клиенту "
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
            if stage == "confirm":
                await _process_confirm(bot, followup)
            elif stage == "week_check":
                await _process_week_check(bot, followup)
            elif stage == "month_reminder":
                await _process_month_reminder(bot, followup)
            else:
                await set_followup_status(followup["order_id"], stage, "skipped")
        except Exception as e:
            log.exception("Ошибка напоминания %s по заказу %s: %s", stage, followup["order_id"], e)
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
