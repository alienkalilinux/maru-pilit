"""Безопасное редактирование сообщений.

Telegram возвращает ошибку "message is not modified", если текст и клавиатура
не изменились (например, пользователь дважды нажал одну и ту же кнопку).
Такие ошибки не должны попадать в глобальный обработчик и пугать в логах.
"""
import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

log = logging.getLogger(__name__)

_TOLERATED = (
    "message is not modified",
    "message can't be edited",
    "message to edit not found",
)


def _is_tolerated(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _TOLERATED)


async def safe_edit(message: Message, text: str, reply_markup=None) -> bool:
    """Редактирует текст сообщения, не падая на безобидных ошибках Telegram.

    Возвращает True, если сообщение уже содержит нужный текст/клавиатуру
    (Telegram отвечает "message is not modified") — это не ошибка.
    """
    try:
        await message.edit_text(text, reply_markup=reply_markup)
        return True
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            return True
        if not _is_tolerated(e):
            log.debug("Не удалось отредактировать сообщение: %s", e)
        return False
    except Exception as e:
        log.debug("Не удалось отредактировать сообщение: %s", e)
        return False


async def safe_edit_markup(message: Message, reply_markup=None) -> bool:
    """Меняет только клавиатуру сообщения, игнорируя безобидные ошибки."""
    try:
        await message.edit_reply_markup(reply_markup=reply_markup)
        return True
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            return True
        if not _is_tolerated(e):
            log.debug("Не удалось обновить клавиатуру: %s", e)
        return False
    except Exception as e:
        log.debug("Не удалось обновить клавиатуру: %s", e)
        return False
