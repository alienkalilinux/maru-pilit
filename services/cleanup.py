"""
Автоматическое удаление прошедших записей.

Когда время записи уже прошло (с учётом запаса ORDER_CLEANUP_GRACE_MINUTES),
запись удаляется:
- из базы данных бота (вместе с комментариями и чатом);
- из Google-таблицы (строка ищется по дате-времени в столбце A).
"""
import logging
from datetime import datetime, timedelta
from typing import Optional

from config import ORDER_CLEANUP_GRACE_MINUTES, TIMEZONE
from database import get_all_orders, delete_order_by_id, has_open_followups
from services.google_sheets import gs_service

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
    Удаляет записи, время которых уже прошло. Возвращает количество удалённых.
    Безопасно вызывать периодически: при отсутствии прошедших записей ничего не делает.
    """
    from keyboards.client import format_slot_label

    grace = timedelta(minutes=ORDER_CLEANUP_GRACE_MINUTES)
    now = _now()

    orders = await get_all_orders()
    expired = []
    for order in orders:
        dt = _appointment_datetime(order)
        if dt is None:
            continue
        # Удаляем, когда запись уже закончилась (начало + запас)
        if now >= dt + grace:
            # Но не раньше, чем отработают напоминания (подтверждение визита,
            # вопрос через неделю, напоминание через три недели).
            if await has_open_followups(order["id"]):
                continue
            expired.append((order, dt))

    if not expired:
        return 0

    removed = 0
    for order, dt in expired:
        label = format_slot_label(order["appointment_date"], order["appointment_time"])
        # Сначала пробуем удалить строку в таблице (не критично, если её нет)
        if gs_service._initialized:
            try:
                gs_service.delete_order_row(label)
            except Exception as e:
                log.exception("Не удалось удалить строку '%s' из Google Sheets: %s", label, e)
        try:
            await delete_order_by_id(order["id"])
            removed += 1
            log.info(
                "Удалена прошедшая запись #%s (%s) — %s %s",
                order["id"], label, order.get("username") or "", "из БД и таблицы",
            )
        except Exception as e:
            log.exception("Не удалось удалить заказ #%s из БД: %s", order.get("id"), e)

    log.info("Автоочистка: удалено прошедших записей — %d (часовой пояс %s)", removed, TIMEZONE)
    return removed
