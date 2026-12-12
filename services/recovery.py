import logging

from database import (
    get_order_by_slot,
    add_order,
    set_google_sheets_row,
    get_user_id_by_username,
    block_user,
    get_blocked_users,
)
from services.google_sheets import gs_service

log = logging.getLogger(__name__)


async def restore_orders_from_sheet() -> int:
    """
    Восстанавливает заказы в SQLite из Google-таблицы.

    Нужно для бесплатных хостингов (например, Render), где файл SQLite может
    обнуляться при перезапуске. Таблица выступает резервным источником записей.
    Существующие слоты не дублируются.
    """
    if not gs_service._initialized:
        return 0

    rows = gs_service.read_orders()
    restored = 0
    for r in rows:
        existing = await get_order_by_slot(r["date"], r["time"])
        if existing:
            if not existing.get("google_sheets_row"):
                await set_google_sheets_row(existing["id"], r["row"])
            continue

        user_id = 0
        if r.get("username"):
            found = await get_user_id_by_username(r["username"])
            if found:
                user_id = found

        order_id = await add_order(
            user_id=user_id,
            username=r.get("username") or None,
            first_name=r.get("username") or "Восстановлено из таблицы",
            service=r.get("service") or "Услуга не указана",
            appointment_date=r["date"],
            appointment_time=r["time"],
            price=int(r.get("price") or 0),
            client_comment=r.get("comment") or None,
            is_promo=1 if r.get("promo") else 0,
        )
        await set_google_sheets_row(order_id, r["row"])
        restored += 1

    if restored:
        log.info("Восстановлено заказов из Google-таблицы: %d", restored)
    else:
        log.info("Восстановление из таблицы не требуется: все записи на месте.")
    return restored


async def restore_blocked_users_from_sheet() -> int:
    """
    Восстанавливает список заблокированных пользователей из отдельного листа
    Google-таблицы (blocked_users). Актуальный список в БД при этом сохраняется,
    а записи из таблицы добавляются/обновляются.
    """
    if not gs_service._initialized:
        return 0

    sheet_users = gs_service.load_blocked_users()
    if not sheet_users:
        # Если в таблице пусто, но в БД что-то есть — сохраняем текущий список
        existing = await get_blocked_users()
        if existing:
            gs_service.sync_blocked_users(existing)
        return 0

    for u in sheet_users:
        blocked_by = None
        if u.get("blocked_by"):
            try:
                blocked_by = int(u["blocked_by"])
            except (TypeError, ValueError):
                blocked_by = None
        await block_user(
            user_id=u["user_id"],
            username=u.get("username"),
            first_name=u.get("first_name"),
            reason=u.get("reason"),
            blocked_by=blocked_by,
        )

    log.info("Восстановлено заблокированных пользователей из таблицы: %d", len(sheet_users))
    return len(sheet_users)
