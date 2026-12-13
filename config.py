import os
import time
from dotenv import load_dotenv

load_dotenv()

# Часовой пояс мастера. На серверах (Render) по умолчанию UTC, из-за чего
# datetime.now() и date.today() давали бы неверное время. Выставляем локальную зону.
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
os.environ["TZ"] = TIMEZONE
try:
    time.tzset()  # доступно на Linux/macOS (Render), на Windows — нет
except AttributeError:
    pass

# Токен бота (берется из .env, НЕ хардкодится в коде)
BOT_TOKEN = os.getenv("BOT_TOKEN", "")

# Ссылка на личный Telegram мастера (для раздела «Помощь»)
MASTER_TG_URL = os.getenv("MASTER_TG_URL", "https://t.me/marusyavrntsv")

# Префикс админского user_id. Админ — любой, чей Telegram ID начинается с "16".
ADMIN_ID_PREFIX = os.getenv("ADMIN_ID_PREFIX", "16")

# Явный список админов (опционально, через запятую). Если пуст — проверяем только по префиксу.
_RAW_ADMIN_IDS = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = [int(x.strip()) for x in _RAW_ADMIN_IDS.split(",") if x.strip().isdigit()]

# Путь к SQLite базе
DB_PATH = os.getenv("DB_PATH", "nail_salon.db")

# Google Sheets
GOOGLE_CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
# На облачном хостинге ключ удобнее передавать через переменную окружения:
# либо как JSON, либо как base64 от JSON.
GOOGLE_CREDENTIALS_JSON = os.getenv("GOOGLE_CREDENTIALS_JSON", "")
GOOGLE_SHEETS_ID = os.getenv("GOOGLE_SHEETS_ID", "")
# Отдельная таблица с расписанием мастера (31 день, свободные/заблокированные часы)
GOOGLE_SCHEDULE_SHEET_ID = os.getenv("GOOGLE_SCHEDULE_SHEET_ID", "")

# Часовые настройки мастера
WORK_START_HOUR = 10
WORK_END_HOUR = 20
LAST_BOOKING_HOUR = 20  # последнее доступное время начала записи
SLOT_MINUTES = 60

# Сколько длится каждая процедура (часы). От этого зависит, какие часы
# блокируются в расписании после записи.
SERVICE_DURATIONS = {
    "Маникюр без покрытия": 1,
    "Маникюр коротких ногтей": 2,
    "Коррекция наращивания": 3,
    "Наращивание": 3,
    "Снятие покрытия": 1,
    "Маникюр-сюрприз (с наращиванием)": 3,
    "Маникюр-сюрприз (без наращивания)": 2,
}

# Перерыв после процедуры (часы). Запись на 12:00 с коррекцией (3 ч)
# блокирует 12:00–15:00, плюс час перерыва — следующая запись с 16:00.
SERVICE_BUFFER_HOURS = 1


def service_occupied_hours(service: str) -> int:
    """Сколько часов занимает услуга вместе с перерывом после неё."""
    return SERVICE_DURATIONS.get(service, 1) + SERVICE_BUFFER_HOURS


# Автоочистка прошедших записей: как часто проверять (мин) и через сколько
# минут после начала записи удалять (по умолчанию — после окончания слота).
CLEANUP_INTERVAL_MINUTES = int(os.getenv("CLEANUP_INTERVAL_MINUTES", "10"))
ORDER_CLEANUP_GRACE_MINUTES = int(os.getenv("ORDER_CLEANUP_GRACE_MINUTES", str(SLOT_MINUTES)))


# ============================================================================
# ОПИСАНИЯ УСЛУГ, ПРЕПАРАТЫ, АЛЛЕРГЕНЫ
# ============================================================================

SERVICE_DESCRIPTIONS = {
    "Маникюр без покрытия": {
        "description": (
            "Обрезание кутикулы, подпиливание формы, "
            "при желании использование лечебного лака для ногтей, "
            "масло для кутикулы."
        ),
    },
    "Маникюр коротких ногтей": {
        "description": (
            "Обработка кутикулы, опил формы, "
            "покрытие ногтей, масло для кутикулы."
        ),
    },
    "Коррекция наращивания": {
        "description": (
            "Для тех, кто пришел с нарощенными ногтями. "
            "Снятие покрытия, обработка кутикулы, укрепление гелем, "
            "покрытие лаком, опил формы, масло для кутикулы."
        ),
    },
    "Наращивание": {
        "description": (
            "Снятие покрытия если есть, "
            "наращивание ногтей любой длины и формы, укрепление гелем, "
            "покрытие лаком, масло для кутикулы."
        ),
    },
    "Снятие покрытия": {
        "description": (
            "Снятие покрытия до голых ногтей."
        ),
    },
}

DESIGN_DESCRIPTIONS = {
    "Однотон": {
        "description": "В один тон любой цвет.",
    },
    "Простой дизайн": {
        "description": "Кошачий глаз, втирка, френч, полька дот, стразы.",
    },
    "Сложный дизайн": {
        "description": "Ручной рисунок, комбинация простых дизайнов, 3д.",
    },
}

# Препараты и аллергены
PRODUCTS_INFO = {
    "Обезжириватель (изопропиловый спирт)": {
        "warning": "Если есть аллергия на антисептики, может быть реакция на этот компонент.",
    },
    "Масло для ногтей": {
        "warning": "Может содержать отдушки, которые вызывают аллергию у чувствительных людей.",
    },
}

# Расписание по умолчанию: Сб и Вс фиксированы 11-22
# Пн-Пт админ может изменить через админ-панель
DEFAULT_MASTER_SCHEDULE = {
    0: {"start_hour": 10, "end_hour": 20, "is_working": True},   # Пн
    1: {"start_hour": 10, "end_hour": 20, "is_working": True},   # Вт
    2: {"start_hour": 10, "end_hour": 20, "is_working": True},   # Ср
    3: {"start_hour": 10, "end_hour": 20, "is_working": True},   # Чт
    4: {"start_hour": 10, "end_hour": 20, "is_working": True},   # Пт
    5: {"start_hour": 11, "end_hour": 22, "is_working": True},   # Сб
    6: {"start_hour": 11, "end_hour": 22, "is_working": True},   # Вс
}

# Анализ подбора маникюра (за доп плату)
ANALYSIS_PRICE = 500
ANALYSIS_DESCRIPTION = (
    "За доплату 500₽ мастер подберет подходящий тип маникюра и дизайна "
    "под твою форму ногтей, состояние кожи и предпочтения."
)


def is_admin(user_id: int) -> bool:
    """Админ — если user_id в явном списке ИЛИ начинается с ADMIN_ID_PREFIX."""
    if user_id in ADMIN_IDS:
        return True
    return str(user_id).startswith(ADMIN_ID_PREFIX)


def is_admin_str(user_id_str: str) -> bool:
    """Проверка по строке (для callback_data и т.п.)."""
    if user_id_str.isdigit() and int(user_id_str) in ADMIN_IDS:
        return True
    return user_id_str.startswith(ADMIN_ID_PREFIX)