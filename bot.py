import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BotCommand, BotCommandScopeChat

from config import (
    BOT_TOKEN,
    ADMIN_ID_PREFIX,
    ADMIN_IDS,
    is_admin,
    GOOGLE_SHEETS_ID,
    CLEANUP_INTERVAL_MINUTES,
)
from services.google_sheets import gs_service
from services.schedule_sheet import (
    schedule_service,
    sync_schedule_sheet,
    restore_blocked_slots_from_sheet,
)
from database import init_db, init_master_schedule, get_master_schedule, get_blocked_slots, get_busy_slots
from services.recovery import restore_orders_from_sheet, restore_blocked_users_from_sheet
from services.history import restore_history_from_sheet
from services.cleanup import cleanup_past_orders
from services.followups import (
    followups_loop,
    rebuild_followups,
    restore_followups_from_sheet,
)
from middlewares.admin_filter import AdminCallbackGuardMiddleware, AdminMessageGuardMiddleware
from handlers.client import router as client_router
from handlers.admin import router as admin_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)


def setup_middlewares(dp: Dispatcher) -> None:
    """Регистрирует middleware защиты админки."""
    dp.message.middleware(AdminMessageGuardMiddleware())
    dp.callback_query.middleware(AdminCallbackGuardMiddleware())


def setup_routers(dp: Dispatcher) -> None:
    """Подключает роутеры."""
    dp.include_router(client_router)
    dp.include_router(admin_router)


async def setup_commands(bot: Bot) -> None:
    """
    В меню команд оставляем только /start.
    Админские команды (/admin, /orders) остаются рабочими, но в меню не показываются.
    """
    only_start = [BotCommand(command="start", description="Главное меню")]

    # Глобально — только /start
    await bot.set_my_commands(only_start)

    # Убираем ранее установленные расширенные наборы у админов,
    # чтобы у них в меню тоже остался только /start.
    for admin_id in ADMIN_IDS:
        try:
            await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=admin_id))
        except TelegramBadRequest as e:
            if "chat not found" in str(e).lower():
                # Админ ещё не писал боту — это нормально, не пугаем в логах.
                log.debug("Команды для админа %s пока нечего очищать: %s", admin_id, e)
            else:
                log.warning("Не удалось очистить команды для админа %s: %s", admin_id, e)
        except Exception as e:
            log.warning("Не удалось очистить команды для админа %s: %s", admin_id, e)


async def cleanup_loop() -> None:
    """Периодически удаляет прошедшие записи из БД и Google-таблицы."""
    # Небольшая пауза, чтобы не мешать восстановлению/старту
    await asyncio.sleep(3)
    while True:
        try:
            await cleanup_past_orders()
        except Exception as e:
            log.exception("Ошибка автоочистки прошедших записей: %s", e)
        try:
            await sync_schedule_sheet()
        except Exception as e:
            log.exception("Ошибка синхронизации расписания: %s", e)
        await asyncio.sleep(max(1, CLEANUP_INTERVAL_MINUTES) * 60)


async def on_startup(bot: Bot) -> None:
    """Действия при запуске."""
    await init_db()
    await init_master_schedule()
    await setup_commands(bot)
    if gs_service.initialize():
        # Если база потерялась (бесплатный хостинг) — восстанавливаем заказы из таблицы
        try:
            await restore_orders_from_sheet()
        except Exception as e:
            log.exception("Не удалось восстановить заказы из Google-таблицы: %s", e)
        try:
            await restore_blocked_users_from_sheet()
        except Exception as e:
            log.exception("Не удалось восстановить заблокированных пользователей: %s", e)
        # История завершённых заказов (последние 30 дней)
        try:
            await restore_history_from_sheet()
        except Exception as e:
            log.exception("Не удалось восстановить историю заказов: %s", e)
        # Состояние напоминаний (подтверждён визит, отправлена неделя/3 недели)
        try:
            await restore_followups_from_sheet()
        except Exception as e:
            log.exception("Не удалось восстановить напоминания из таблицы: %s", e)

    # Таблица-расписание мастера (31 день, свободные/заблокированные часы)
    if schedule_service.initialize():
        try:
            await restore_blocked_slots_from_sheet()
        except Exception as e:
            log.exception("Не удалось восстановить блокировки из таблицы расписания: %s", e)
        try:
            await sync_schedule_sheet()
        except Exception as e:
            log.exception("Не удалось обновить таблицу расписания: %s", e)

    # Восстанавливаем напоминания по уже существующим записям
    try:
        await rebuild_followups()
    except Exception as e:
        log.exception("Не удалось восстановить напоминания: %s", e)

    # Запускаем фоновую автоочистку прошедших записей
    asyncio.create_task(cleanup_loop())

    # Напоминания: подтверждение визита, состояние ногтей, обновление маникюра
    asyncio.create_task(followups_loop(bot))

    # Загружаем и логируем текущие блокировки и расписание из БД (подтверждаем, что данные persistent)
    blocked = await get_blocked_slots()
    schedule = await get_master_schedule()
    busy = await get_busy_slots()
    log.info("Загружено из БД: %d заблокированных слотов, %d busy слотов, расписание мастера (%d дней)",
             len(blocked), len(busy), len(schedule))
    log.info("Бот запущен. Админ-префикс: %s", ADMIN_ID_PREFIX)


async def on_shutdown(bot: Bot) -> None:
    global _shutting_down
    _shutting_down = True
    await bot.session.close()
    log.info("Бот остановлен.")


_shutting_down = False


async def main() -> None:
    if not BOT_TOKEN:
        log.error("BOT_TOKEN не задан в .env!")
        sys.exit(1)

    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    setup_middlewares(dp)
    setup_routers(dp)

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    # Глобальный обработчик ошибок — чтобы видеть, почему бот "молчит"
    @dp.errors()
    async def global_error_handler(event, exception=None):
        if isinstance(exception, TelegramBadRequest):
            text = str(exception).lower()
            # Безобидные ответы Telegram (кнопку нажали дважды и т.п.)
            if any(m in text for m in (
                "message is not modified",
                "message can't be edited",
                "message to edit not found",
                "query is too old",
                "query id is invalid",
            )):
                log.debug("Игнорируем ответ Telegram: %s", exception)
                return True
        log.exception("Необработанное исключение: %s", exception)
        return True

    # Держим polling живым: если он неожиданно остановится — перезапускаем.
    while not _shutting_down:
        try:
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
            break
        except Exception as e:
            log.exception("Polling упал, перезапуск через 5 секунд: %s", e)
            await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Остановка по запросу пользователя.")