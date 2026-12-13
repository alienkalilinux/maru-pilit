"""
Автоматическое обслуживание прошедших записей.

Когда время записи уже прошло (с учётом запаса ORDER_CLEANUP_GRACE_MINUTES):
- отменённые заказы удаляются;
- состоявшиеся заказы уходят в историю («✓ Завершённые»), строка убирается
  из основной таблицы записей;
- история хранится HISTORY_KEEP_DAYS дней и затем удаляется.
"""
import logging
from datetime import datetime, timedelta
from typing import Optional

from config import ORDER_CLEANUP_GRACE_MINUTES, SERVICE_DURATIONS, TIMEZONE
from database import (
    get_all_orders,
    delete_order_by_id,
    has_open_followups,
    update_order_status,
)
from services.google_sheets import gs_service
from services.history import HISTORY_KEEP_DAYS, sync_history_sheet

log = logging.getLogger(__name__)


def _appointment_datetime(order: dict) -> Optional[datetime]:
    """Собирает дату и время записи в datetime. Возвращает None при ошибке."""
    try:
        return datetime.strptime(
            f"{order['appointment_date']} {order['appointment_time']}",
            "%Y-%m-%d %H:%M",
        )
    except (KeyError, ValueError, TypeError):
        return None


def _now() -> datetime:
    """Текущее локальное время мастера (часовой пояс задаётся в config)."""
    return datetime.now()


async def cleanup_past_orders() -> int:
    """
    Переводит прошедшие записи в историю и удаляет старую историю.
    Возвращает количество удалённых записей.
    """
    from keyboards.client import format_slot_label

    grace = timedelta(minutes=ORDER_CLEANUP_GRACE_MINUTES)
    now = _now()

    orders = await get_all_orders()
    removed = 0
    archived = 0
    for order in orders:
        dt = _appointment_datetime(order)
        if dt is None:
            continue

        status = order.get("status")

        if status == "done":
            # История: удаляем только через HISTORY_KEEP_DAYS дней
            if now >= dt + timedelta(days=HISTORY_KEEP_DAYS):
                try:
                    await delete_order_by_id(order["id"])
                    removed += 1
                except Exception as e:
                    log.exception("Не удалось удалить старую историю #%s: %s", order.get("id"), e)
            continue

        if status == "cancelled":
            if now < dt + grace:
                continue
            if await has_open_followups(order["id"]):
                continue
            label = format_slot_label(order["appointment_date"], order["appointment_time"])
            if gs_service._initialized:
                try:
                    gs_service.delete_order_row(label)
                except Exception as e:
                    log.exception("Не удалось удалить строку '%s' из Google Sheets: %s", label, e)
            try:
                await delete_order_by_id(order["id"])
                removed += 1
            except Exception as e:
                log.exception("Не удалось удалить отменённый заказ #%s: %s", order.get("id"), e)
            continue

        # Активный заказ переносим в историю только после окончания процедуры,
        # а не через час от её начала — иначе двух- и трёхчасовые услуги
        # оказывались в «Завершённых» ещё во время визита.
        duration = SERVICE_DURATIONS.get(order.get("service", ""), 1)
        if now < dt + timedelta(hours=duration) + grace:
            continue

        # Визит состоялся — переносим заказ в историю, не дожидаясь напоминаний
        label = format_slot_label(order["appointment_date"], order["appointment_time"])
        if gs_service._initialized:
            try:
                gs_service.delete_order_row(label)
            except Exception as e:
                log.exception("Не удалось убрать строку '%s' из Google Sheets: %s", label, e)
        await update_order_status(order["id"], "done")
        archived += 1

    if archived:
        log.info("Автоочистка: перенесено в историю — %d", archived)
    if removed:
        log.info("Автоочистка: удалено записей — %d (часовой пояс %s)", removed, TIMEZONE)

    await sync_history_sheet()
    return removed
