"""
Синхронизация таблицы-расписания мастера с данными бота.

В таблице 31 строка — по одной на будущий день (начиная с завтрашнего).
Первая строка листа — шапка, её бот не трогает: данные пишутся начиная со
второй строки. Столбцы:
  A — дата, например «13 Декабря Понедельник»;
  B — свободные часы, например «13:00, 15:00, 16:00»;
  C — часы, заблокированные админом, например «14:00, 17:00»;
  D — «✓», если день недоступен целиком (тогда B и C пустые, а строка красная).

Когда день проходит, строки просто перезаписываются: таблица «съезжает»
на строку вверх и внизу появляется новый день. Строка-шапка при этом остаётся
на месте.

Заблокированные слоты дополнительно складываются в скрытую вкладку
«blocked_slots», чтобы пережить перезапуск SQLite на бесплатном хостинге.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import List, Optional

from config import GOOGLE_SCHEDULE_SHEET_ID, LAST_BOOKING_HOUR
from database import (
    get_master_schedule,
    get_blocked_slots,
    get_busy_slots,
    add_blocked_slot,
)
from keyboards.client import WEEKDAYS_RU_FULL, MONTHS_RU
from services.google_sheets import GSPREAD_AVAILABLE, build_credentials

try:
    import gspread
except Exception:  # pragma: no cover
    gspread = None

logger = logging.getLogger(__name__)

DAYS_AHEAD = 31
HEADER_ROWS = 1  # первая строка листа — шапка, её бот не трогает
BLOCKED_TAB = "blocked_slots"
RED = {"backgroundColor": {"red": 0.92, "green": 0.60, "blue": 0.60}}
WHITE = {"backgroundColor": {"red": 1, "green": 1, "blue": 1}}


def _date_label(d: date) -> str:
    month = MONTHS_RU[d.month].capitalize()
    return f"{d.day} {month} {WEEKDAYS_RU_FULL[d.weekday()]}"


def _work_hours(day_schedule: Optional[dict]) -> set:
    """Рабочие часы дня (строки «ЧЧ:00»), последний слот — не позже LAST_BOOKING_HOUR."""
    if not day_schedule or not day_schedule.get("is_working", 1):
        return set()
    end = min(day_schedule["end_hour"], LAST_BOOKING_HOUR)
    return {f"{h:02d}:00" for h in range(day_schedule["start_hour"], end + 1)}


def build_schedule_rows(
    schedule: List[dict],
    blocked: List[dict],
    busy: List[dict],
    start: Optional[date] = None,
) -> List[list]:
    """Собирает 31 строку расписания для Google-таблицы."""
    if start is None:
        start = datetime.now().date() + timedelta(days=1)

    sched_by_dow = {s["day_of_week"]: s for s in schedule}
    blocked_by_date: dict = {}
    for b in blocked:
        blocked_by_date.setdefault(b["appointment_date"], set()).add(b["appointment_time"])
    busy_by_date: dict = {}
    for b in busy:
        busy_by_date.setdefault(b["appointment_date"], set()).add(b["appointment_time"])

    rows: List[list] = []
    for i in range(DAYS_AHEAD):
        d = start + timedelta(days=i)
        key = d.strftime("%Y-%m-%d")
        work = _work_hours(sched_by_dow.get(d.weekday()))
        day_blocked = blocked_by_date.get(key, set())
        day_busy = busy_by_date.get(key, set())

        whole_day = (not work) or work <= day_blocked
        if whole_day:
            rows.append([_date_label(d), "", "", "✓"])
            continue

        free = sorted(work - day_blocked - day_busy)
        blocked_in_work = sorted(day_blocked & work)
        rows.append([
            _date_label(d),
            ", ".join(free),
            ", ".join(blocked_in_work),
            "",
        ])
    return rows


class ScheduleSheetService:
    def __init__(self) -> None:
        self.client = None
        self.spreadsheet = None
        self.ws = None
        self._initialized = False

    def initialize(self) -> bool:
        if not GSPREAD_AVAILABLE:
            logger.warning("gspread не установлен — таблица расписания недоступна.")
            return False
        if not GOOGLE_SCHEDULE_SHEET_ID:
            logger.warning("GOOGLE_SCHEDULE_SHEET_ID не указан — таблица расписания недоступна.")
            return False
        try:
            creds = build_credentials()
            if creds is None:
                logger.warning("Ключ Google не найден — таблица расписания недоступна.")
                return False
            self.client = gspread.authorize(creds)
            self.spreadsheet = self.client.open_by_key(GOOGLE_SCHEDULE_SHEET_ID)
            self.ws = self.spreadsheet.sheet1
            self._initialized = True
            logger.info("Таблица расписания подключена.")
            return True
        except Exception as e:
            logger.exception("Не удалось подключиться к таблице расписания: %s", e)
            return False

    # ------------------------------------------------------------------
    # Основной лист расписания
    # ------------------------------------------------------------------

    def write_rows(self, rows: List[list]) -> bool:
        if not self._initialized:
            return False
        try:
            first = HEADER_ROWS + 1
            last = HEADER_ROWS + len(rows)
            # На случай, если лист короче нужного числа строк — расширяем его,
            # не задевая содержимое (шапку в том числе).
            if self.ws.row_count < last:
                self.ws.add_rows(last - self.ws.row_count)

            self.ws.update(f"A{first}:D{last}", rows, value_input_option="RAW")

            # Заливку применяем одним batch_update: сначала белый фон на все
            # строки данных, затем красный на строки полностью закрытых дней.
            sheet_id = self.ws.id
            requests = [{
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": first - 1,
                        "endRowIndex": last,
                        "startColumnIndex": 0,
                        "endColumnIndex": 4,
                    },
                    "cell": {"userEnteredFormat": WHITE},
                    "fields": "userEnteredFormat.backgroundColor",
                }
            }]
            for i, row in enumerate(rows, start=first):
                if row[3]:
                    requests.append({
                        "repeatCell": {
                            "range": {
                                "sheetId": sheet_id,
                                "startRowIndex": i - 1,
                                "endRowIndex": i,
                                "startColumnIndex": 0,
                                "endColumnIndex": 4,
                            },
                            "cell": {"userEnteredFormat": RED},
                            "fields": "userEnteredFormat.backgroundColor",
                        }
                    })
            self.spreadsheet.batch_update({"requests": requests})
            return True
        except Exception as e:
            logger.exception("Не удалось записать расписание в Google-таблицу: %s", e)
            return False

    # ------------------------------------------------------------------
    # Скрытая вкладка с блокировками (переживает перезапуск)
    # ------------------------------------------------------------------

    def _get_blocked_ws(self):
        try:
            return self.spreadsheet.worksheet(BLOCKED_TAB)
        except Exception:
            ws = self.spreadsheet.add_worksheet(title=BLOCKED_TAB, rows=2000, cols=2)
            ws.append_row(["date", "time"], value_input_option="RAW")
            try:
                self.spreadsheet.batch_update({"requests": [{
                    "updateSheetProperties": {
                        "properties": {"sheetId": ws.id, "hidden": True},
                        "fields": "hidden",
                    }
                }]})
            except Exception as e:
                logger.warning("Не удалось скрыть вкладку %s: %s", BLOCKED_TAB, e)
            return ws

    def save_blocked_slots(self, blocked: List[dict]) -> bool:
        if not self._initialized:
            return False
        try:
            ws = self._get_blocked_ws()
            ws.clear()
            rows = [["date", "time"]]
            for b in blocked:
                rows.append([b["appointment_date"], b["appointment_time"]])
            ws.update(f"A1:B{len(rows)}", rows, value_input_option="RAW")
            return True
        except Exception as e:
            logger.exception("Не удалось сохранить блокировки в таблицу: %s", e)
            return False

    def load_blocked_slots(self) -> List[dict]:
        if not self._initialized:
            return []
        try:
            rows = self._get_blocked_ws().get_all_values()
        except Exception as e:
            logger.exception("Не удалось прочитать блокировки из таблицы: %s", e)
            return []
        result = []
        for row in rows[1:]:
            if len(row) < 2:
                continue
            d = (row[0] or "").strip()
            t = (row[1] or "").strip()
            if d and t:
                result.append({"appointment_date": d, "appointment_time": t})
        return result


schedule_service = ScheduleSheetService()


async def sync_schedule_sheet() -> None:
    """Перестраивает таблицу расписания и сохраняет блокировки. Ошибки не пробрасывает."""
    if not schedule_service._initialized:
        return
    try:
        schedule = await get_master_schedule()
        blocked = await get_blocked_slots()
        busy = await get_busy_slots()
        rows = build_schedule_rows(schedule, blocked, busy)
        await asyncio.to_thread(schedule_service.write_rows, rows)
        await asyncio.to_thread(schedule_service.save_blocked_slots, blocked)
    except Exception as e:
        logger.exception("Ошибка синхронизации таблицы расписания: %s", e)


async def restore_blocked_slots_from_sheet() -> int:
    """Возвращает заблокированные слоты из таблицы в БД после перезапуска."""
    if not schedule_service._initialized:
        return 0
    try:
        rows = await asyncio.to_thread(schedule_service.load_blocked_slots)
    except Exception as e:
        logger.exception("Не удалось восстановить блокировки из таблицы: %s", e)
        return 0
    restored = 0
    for r in rows:
        await add_blocked_slot(r["appointment_date"], r["appointment_time"], "restored")
        restored += 1
    if restored:
        logger.info("Восстановлено блокировок из таблицы расписания: %d", restored)
    return restored
