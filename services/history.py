"""История завершённых заказов.

Заказ уходит в историю, когда его время прошло. История видна админу во
вкладке «✓ Завершённые» и хранится 30 дней, затем удаляется.

Так как SQLite на бесплатном хостинге может обнуляться, история дублируется
в скрытую вкладку «history» таблицы заказов и восстанавливается при старте.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from database import (
    add_order,
    get_all_completed_orders,
    get_order_by_slot,
    set_order_user_id,
)
from services.google_sheets import gs_service

log = logging.getLogger(__name__)

HISTORY_KEEP_DAYS = 30

_last_synced_signature = None


def _appointment_dt(order: dict) -> Optional[datetime]:
    try:
        return datetime.strptime(
            f"{order['appointment_date']} {order['appointment_time']}",
            "%Y-%m-%d %H:%M",
        )
    except (KeyError, ValueError, TypeError):
        return None


async def sync_history_sheet() -> None:
    """Перезаписывает скрытую вкладку истории (если данные изменились)."""
    global _last_synced_signature
    if not gs_service._initialized:
        return
    try:
        orders = await get_all_completed_orders()
        signature = tuple(
            (o["appointment_date"], o["appointment_time"], o["user_id"],
             o.get("service"), o.get("price"), o.get("status"))
            for o in orders
        )
        if signature == _last_synced_signature:
            return
        await asyncio.to_thread(gs_service.sync_history, orders)
        _last_synced_signature = signature
    except Exception as e:
        log.exception("Не удалось сохранить историю заказов в таблицу: %s", e)


async def restore_history_from_sheet() -> int:
    """Возвращает историю завершённых заказов из таблицы в БД после перезапуска."""
    if not gs_service._initialized:
        return 0
    try:
        rows = await asyncio.to_thread(gs_service.load_history)
    except Exception as e:
        log.exception("Не удалось прочитать историю заказов из таблицы: %s", e)
        return 0

    now = datetime.now()
    restored = 0
    for r in rows:
        # Старше 30 дней не восстанавливаем — история уже неактуальна
        try:
            dt = datetime.strptime(f"{r['date']} {r['time']}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if dt < now - timedelta(days=HISTORY_KEEP_DAYS):
            continue
        if await get_order_by_slot(r["date"], r["time"]):
            existing = await get_order_by_slot(r["date"], r["time"])
            if existing and r["user_id"] and not existing.get("user_id"):
                await set_order_user_id(existing["id"], r["user_id"])
            continue
        await add_order(
            user_id=r["user_id"],
            username=r["username"],
            first_name=r["first_name"],
            service=r["service"],
            appointment_date=r["date"],
            appointment_time=r["time"],
            price=r["price"],
            client_comment=r["comment"],
            is_promo=r["promo"],
            status="done",
        )
        restored += 1
    if restored:
        log.info("Восстановлено завершённых заказов из таблицы: %d", restored)
    return restored
