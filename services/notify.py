"""Надёжная отправка уведомлений администраторам.

Все уведомления идут через эту функцию, чтобы:
- ошибка отправки одному админу не мешала остальным;
- в логах было видно, кому уведомление ушло, а кому нет.
"""
import logging

from config import ADMIN_IDS

log = logging.getLogger(__name__)

DEFAULT_ADMIN_ID = 1643723198


async def notify_admins(bot, text: str, reply_markup=None, skip=()) -> int:
    """Отправляет текст всем админам. Возвращает число успешных отправок."""
    admin_ids = ADMIN_IDS or [DEFAULT_ADMIN_ID]
    sent = 0
    for admin_id in admin_ids:
        if admin_id in skip:
            continue
        try:
            await bot.send_message(admin_id, text, reply_markup=reply_markup)
            sent += 1
            log.info("Уведомление отправлено админу %s", admin_id)
        except Exception as e:
            log.exception("Не удалось уведомить админа %s: %s", admin_id, e)
    if not sent:
        log.error(
            "Уведомление не доставлено ни одному админу (ADMIN_IDS=%s). "
            "Проверь, что каждый админ запускал бота и не заблокировал его.",
            admin_ids,
        )
    return sent
