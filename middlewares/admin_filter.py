from typing import Any, Awaitable, Callable, Dict
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, CallbackQuery, Message

from config import is_admin, is_admin_str


class IsAdminFilter:
    """Фильтр: проверяет, что пользователь — админ (user_id начинается с '16' или в списке ADMIN_IDS)."""

    async def __call__(self, obj: TelegramObject, *args, **kwargs) -> bool:
        user_id = getattr(obj, "from_user", None)
        if user_id is None:
            return False
        return is_admin(user_id.id)


class IsNotAdminFilter:
    """Фильтр: пропускает только НЕ-админов (клиентов)."""

    async def __call__(self, obj: TelegramObject, *args, **kwargs) -> bool:
        user = getattr(obj, "from_user", None)
        if user is None:
            return False
        return not is_admin(user.id)


class AdminCallbackGuardMiddleware(BaseMiddleware):
    """
    Middleware, которая блокирует все callback_query с данными, начинающимися на 'admin:',
    если пользователь не является админом. Срабатывает ДО роутинга, поэтому не-админ
    никогда не попадёт в админ-хендлеры, даже если угадает callback_data.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery):
            cb_data = event.data or ""
            if cb_data.startswith("admin:"):
                if not is_admin(event.from_user.id):
                    # Нейтральный ответ, не раскрывающий существование админки
                    await event.answer("Неизвестная команда", show_alert=True)
                    return None
        return await handler(event, data)


class AdminMessageGuardMiddleware(BaseMiddleware):
    """
    Блокирует сообщения-команды админки (/admin и т.п.) для не-админов на уровне middleware.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if isinstance(event, Message):
            text = event.text or ""
            if text.startswith("/admin") or text.startswith("/orders"):
                if not is_admin(event.from_user.id):
                    # Не отвечаем вообще — как будто команды не существует
                    return None
        return await handler(event, data)