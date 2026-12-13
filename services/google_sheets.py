import os
import re
import json
import base64
import logging
from datetime import datetime, date
from typing import Optional

try:
    import gspread
    from google.oauth2.service_account import Credentials
    GSPREAD_AVAILABLE = True
except Exception:  # pragma: no cover
    gspread = None
    Credentials = None
    GSPREAD_AVAILABLE = False

from config import GOOGLE_CREDENTIALS_FILE, GOOGLE_CREDENTIALS_JSON, GOOGLE_SHEETS_ID

logger = logging.getLogger(__name__)


def build_credentials():
    """Собирает credentials сервисного аккаунта Google из env или файла."""
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    if GOOGLE_CREDENTIALS_JSON:
        raw = GOOGLE_CREDENTIALS_JSON.strip()
        if not raw.startswith("{"):
            # поддержка base64-кодированного JSON
            raw = base64.b64decode(raw).decode("utf-8")
        info = json.loads(raw)
        return Credentials.from_service_account_info(info, scopes=scopes)
    if os.path.exists(GOOGLE_CREDENTIALS_FILE):
        return Credentials.from_service_account_file(GOOGLE_CREDENTIALS_FILE, scopes=scopes)
    return None

# Столбцы таблицы (пользовательская структура):
# A: Дата записи (Понедельник 7 декабря 12:00)
# B: Юзернейм (@username)
# C: Стоимость
# D: Тип ногтей (услуга)
# E: Дизайн (✓ или ✕)
# F: Описание дизайна (или -)
# G: Комментарий к записи
# H: Акция (🎁 Акция — если заказ по акции)
SHEET_HEADERS = [
    "Дата записи",
    "Юзернейм",
    "Стоимость",
    "Тип ногтей",
    "Дизайн",
    "Описание дизайна",
    "Комментарий к записи",
    "Акция",
]


class GoogleSheetsService:
    def __init__(self) -> None:
        self.client = None
        self.spreadsheet = None
        self.worksheet = None
        self._initialized = False

    def initialize(self) -> bool:
        if not GSPREAD_AVAILABLE:
            logger.warning("gspread не установлен.")
            return False
        if not GOOGLE_CREDENTIALS_JSON and not os.path.exists(GOOGLE_CREDENTIALS_FILE):
            logger.warning("Ключ Google не найден ни в GOOGLE_CREDENTIALS_JSON, ни в файле '%s'.", GOOGLE_CREDENTIALS_FILE)
            return False
        if not GOOGLE_SHEETS_ID:
            logger.warning("GOOGLE_SHEETS_ID не указан в .env.")
            return False
        try:
            creds = build_credentials()
            if creds is None:
                logger.warning(
                    "Ключ Google не найден ни в GOOGLE_CREDENTIALS_JSON, ни в файле '%s'.",
                    GOOGLE_CREDENTIALS_FILE,
                )
                return False
            self.client = gspread.authorize(creds)
            self.spreadsheet = self.client.open_by_key(GOOGLE_SHEETS_ID)
            self.worksheet = self.spreadsheet.sheet1
            self._ensure_headers()
            self._initialized = True
            logger.info("Google Sheets подключён успешно.")
            return True
        except Exception as e:
            logger.exception("Не удалось подключиться к Google Sheets: %s", e)
            return False

    def _ensure_headers(self) -> None:
        """Шапку не создаём автоматически — пользователь кастомизирует таблицу сам.

        Но если столбца «Акция» нет, аккуратно подписываем его в H1.
        """
        try:
            values = self.worksheet.get_all_values()
            if not values:
                return
            header = values[0]
            if len(header) < 8 or not str(header[7]).strip():
                self.worksheet.update_cell(1, 8, "Акция")
        except Exception:
            pass

    def append_order(self, order_data: dict) -> Optional[int]:
        """
        Добавляет строку заказа в таблицу, начиная со второй строки.
        order_data ключи: appointment_date_time, username, price, service,
        design_has_emoji, design_description, client_comment, promo
        """
        if not self._initialized:
            return None
        try:
            row = [
                order_data.get("appointment_date_time", ""),
                order_data.get("username", "") or "",
                order_data.get("price", 0),
                order_data.get("service", ""),
                order_data.get("design_has_emoji", ""),
                order_data.get("design_description", "-"),
                order_data.get("client_comment", "") or "",
                order_data.get("promo", "") or "",
            ]
            # Ищем последнюю непустую строку по всем столбцам, чтобы не затирать данные
            all_values = self.worksheet.get_all_values()
            last_row = 0
            for i, existing in enumerate(all_values, start=1):
                if any(str(cell).strip() for cell in existing):
                    last_row = i
            target_row = last_row + 1

            self.worksheet.update(f"A{target_row}:H{target_row}", [row], value_input_option="RAW")
            return target_row
        except Exception as e:
            logger.exception("Не удалось записать заказ в Google Sheets: %s", e)
            return None

    def sync_with_orders(self, orders: list) -> dict:
        """
        Полная синхронизация таблицы с заказами из БД:
        - удаляет строки, которых нет среди текущих заказов;
        - добавляет строки для заказов, которых нет в таблице.
        Строка 1 (шапка) не трогается. Возвращает статистику.
        """
        if not self._initialized:
            return {"deleted": 0, "added": 0}

        from keyboards.client import format_slot_label

        def _norm(value: str) -> str:
            return "".join((value or "").split()).lower()

        def _label(order: dict) -> str:
            return format_slot_label(order["appointment_date"], order["appointment_time"])

        def _row(order: dict) -> list:
            username = f"@{order['username']}" if order.get("username") else "@—"
            return [
                _label(order),
                username,
                order.get("price", 0),
                order.get("service", ""),
                "—",
                "-",
                order.get("client_comment") or "",
                "🎁 Акция" if order.get("is_promo") else "",
            ]

        deleted = 0
        added = 0
        try:
            all_values = self.worksheet.get_all_values()
            wanted = {_norm(_label(o)): o for o in orders}

            # Удаляем лишние строки (снизу вверх, чтобы не сбить индексы)
            to_delete = []
            for i, existing in enumerate(all_values, start=1):
                if i == 1:  # шапка
                    continue
                cell_a = existing[0] if existing else ""
                if not str(cell_a).strip():
                    continue
                if _norm(cell_a) not in wanted:
                    to_delete.append(i)
            for i in sorted(to_delete, reverse=True):
                self.worksheet.delete_rows(i)
            deleted = len(to_delete)

            # Добавляем отсутствующие заказы
            current = self.worksheet.get_all_values()
            present = {_norm(row[0] if row else "") for row in current[1:]}
            rows_to_add = [_row(o) for label_norm, o in wanted.items() if label_norm not in present]
            if rows_to_add:
                self.worksheet.append_rows(rows_to_add, value_input_option="RAW")
            added = len(rows_to_add)
        except Exception as e:
            logger.exception("Ошибка синхронизации Google Sheets: %s", e)
        return {"deleted": deleted, "added": added}

    def read_orders(self) -> list:
        """
        Читает заказы из Google-таблицы и превращает их обратно в структуру заказов.
        Используется для восстановления базы, если SQLite потерялся.
        Формат ячейки A: 'Понедельник 14 декабря в 12:00'.
        """
        if not self._initialized:
            return []

        from keyboards.client import WEEKDAYS_RU_FULL, MONTHS_RU

        month_rev = {v.lower(): k for k, v in MONTHS_RU.items()}
        today = date.today()
        orders = []
        try:
            all_values = self.worksheet.get_all_values()
        except Exception as e:
            logger.exception("Не удалось прочитать Google Sheets: %s", e)
            return []

        for i, row in enumerate(all_values, start=1):
            if i == 1:  # шапка
                continue
            cell_a = (row[0] if row else "").strip()
            if not cell_a:
                continue
            m = re.match(
                r"^(?P<wd>\S+)\s+(?P<day>\d{1,2})\s+(?P<mon>\S+)\s+в\s+(?P<time>\d{1,2}:\d{2})$",
                cell_a.lower(),
            )
            if not m:
                continue
            month = month_rev.get(m.group("mon"))
            if not month:
                continue
            day = int(m.group("day"))
            time_str = m.group("time")
            year = today.year
            try:
                dt = date(year, month, day)
            except ValueError:
                continue
            # Разрешаем неоднозначность года на границе Нового года
            if dt > today and (dt - today).days > 300:
                try:
                    dt = date(year - 1, month, day)
                except ValueError:
                    pass
            elif (today - dt).days > 300:
                try:
                    dt = date(year + 1, month, day)
                except ValueError:
                    pass

            def cell(idx: int) -> str:
                return row[idx].strip() if len(row) > idx and row[idx] else ""

            price_raw = cell(2).replace(" ", "").replace("₽", "").replace(".", "")
            try:
                price = int(price_raw)
            except ValueError:
                price = 0

            orders.append({
                "date": dt.strftime("%Y-%m-%d"),
                "time": time_str,
                "username": cell(1).lstrip("@"),
                "price": price,
                "service": cell(3),
                "design": cell(4),
                "design_desc": cell(5),
                "comment": cell(6),
                "promo": cell(7),
                "row": i,
            })
        return orders

    # Заблокированных пользователей храним на отдельном листе, чтобы список
    # пережил сброс SQLite на бесплатном хостинге.
    BLOCKED_SHEET_NAME = "blocked_users"
    BLOCKED_HEADERS = ["user_id", "username", "first_name", "reason", "blocked_by", "created_at"]

    def _get_blocked_worksheet(self):
        """Возвращает лист blocked_users, создавая его при необходимости."""
        try:
            return self.spreadsheet.worksheet(self.BLOCKED_SHEET_NAME)
        except Exception:
            ws = self.spreadsheet.add_worksheet(
                title=self.BLOCKED_SHEET_NAME, rows=1000, cols=len(self.BLOCKED_HEADERS)
            )
            ws.append_row(self.BLOCKED_HEADERS, value_input_option="RAW")
            return ws

    def sync_blocked_users(self, users: list) -> None:
        """Полностью перезаписывает лист заблокированных пользователей."""
        if not self._initialized:
            return
        try:
            ws = self._get_blocked_worksheet()
            ws.clear()
            rows = [self.BLOCKED_HEADERS]
            for u in users:
                rows.append([
                    u.get("user_id", ""),
                    u.get("username") or "",
                    u.get("first_name") or "",
                    u.get("reason") or "",
                    u.get("blocked_by") or "",
                    u.get("created_at") or "",
                ])
            ws.update("A1", rows, value_input_option="RAW")
        except Exception as e:
            logger.exception("Не удалось сохранить заблокированных пользователей в таблицу: %s", e)

    def load_blocked_users(self) -> list:
        """Читает заблокированных пользователей из отдельного листа."""
        if not self._initialized:
            return []
        try:
            ws = self._get_blocked_worksheet()
            values = ws.get_all_values()
        except Exception as e:
            logger.exception("Не удалось прочитать заблокированных пользователей из таблицы: %s", e)
            return []

        users = []
        for row in values[1:]:
            if not row or not str(row[0]).strip():
                continue
            try:
                user_id = int(str(row[0]).strip())
            except ValueError:
                continue
            users.append({
                "user_id": user_id,
                "username": row[1].strip() if len(row) > 1 and row[1] else None,
                "first_name": row[2].strip() if len(row) > 2 and row[2] else None,
                "reason": row[3].strip() if len(row) > 3 and row[3] else None,
                "blocked_by": row[4].strip() if len(row) > 4 and row[4] else None,
                "created_at": row[5].strip() if len(row) > 5 and row[5] else None,
            })
        return users

    # Напоминания после визита храним в скрытой вкладке, чтобы они пережили
    # сброс SQLite на бесплатном хостинге (иначе подтверждённый визит
    # спрашивался бы заново при каждом перезапуске).
    FOLLOWUPS_TAB = "followups"
    FOLLOWUP_HEADERS = ["date", "time", "stage", "due_at", "status", "user_id"]

    def _get_followups_worksheet(self):
        """Возвращает скрытый лист followups, создавая его при необходимости."""
        try:
            return self.spreadsheet.worksheet(self.FOLLOWUPS_TAB)
        except Exception:
            ws = self.spreadsheet.add_worksheet(
                title=self.FOLLOWUPS_TAB, rows=3000, cols=len(self.FOLLOWUP_HEADERS)
            )
            ws.append_row(self.FOLLOWUP_HEADERS, value_input_option="RAW")
            try:
                self.spreadsheet.batch_update({"requests": [{
                    "updateSheetProperties": {
                        "properties": {"sheetId": ws.id, "hidden": True},
                        "fields": "hidden",
                    }
                }]})
            except Exception as e:
                logger.warning("Не удалось скрыть вкладку %s: %s", self.FOLLOWUPS_TAB, e)
            return ws

    def sync_followups(self, rows: list) -> None:
        """Полностью перезаписывает лист напоминаний."""
        if not self._initialized:
            return
        try:
            ws = self._get_followups_worksheet()
            values = [self.FOLLOWUP_HEADERS]
            for r in rows:
                values.append([
                    r.get("appointment_date", ""),
                    r.get("appointment_time", ""),
                    r.get("stage", ""),
                    r.get("due_at", ""),
                    r.get("status", ""),
                    r.get("user_id", 0),
                ])
            ws.clear()
            ws.update(f"A1:F{len(values)}", values, value_input_option="RAW")
        except Exception as e:
            logger.exception("Не удалось сохранить напоминания в таблицу: %s", e)

    def load_followups(self) -> list:
        """Читает напоминания из скрытого листа."""
        if not self._initialized:
            return []
        try:
            values = self._get_followups_worksheet().get_all_values()
        except Exception as e:
            logger.exception("Не удалось прочитать напоминания из таблицы: %s", e)
            return []
        result = []
        for row in values[1:]:
            if len(row) < 5:
                continue
            date_s = (row[0] or "").strip()
            time_s = (row[1] or "").strip()
            stage = (row[2] or "").strip()
            due_at = (row[3] or "").strip()
            status = (row[4] or "").strip()
            try:
                user_id = int(str(row[5]).strip() or 0) if len(row) > 5 else 0
            except ValueError:
                user_id = 0
            if date_s and time_s and stage and due_at:
                result.append({
                    "date": date_s,
                    "time": time_s,
                    "stage": stage,
                    "due_at": due_at,
                    "status": status or "pending",
                    "user_id": user_id,
                })
        return result

    # История завершённых заказов (30 дней). Храним в скрытой вкладке, чтобы
    # она переживала сброс SQLite и не засоряла основную таблицу записей.
    HISTORY_TAB = "history"
    HISTORY_HEADERS = [
        "date", "time", "user_id", "username", "first_name",
        "service", "price", "comment", "promo",
    ]

    def _get_history_worksheet(self):
        try:
            return self.spreadsheet.worksheet(self.HISTORY_TAB)
        except Exception:
            ws = self.spreadsheet.add_worksheet(
                title=self.HISTORY_TAB, rows=3000, cols=len(self.HISTORY_HEADERS)
            )
            ws.append_row(self.HISTORY_HEADERS, value_input_option="RAW")
            try:
                self.spreadsheet.batch_update({"requests": [{
                    "updateSheetProperties": {
                        "properties": {"sheetId": ws.id, "hidden": True},
                        "fields": "hidden",
                    }
                }]})
            except Exception as e:
                logger.warning("Не удалось скрыть вкладку %s: %s", self.HISTORY_TAB, e)
            return ws

    def sync_history(self, orders: list) -> None:
        """Полностью перезаписывает лист истории завершённых заказов."""
        if not self._initialized:
            return
        try:
            ws = self._get_history_worksheet()
            values = [self.HISTORY_HEADERS]
            for o in orders:
                values.append([
                    o.get("appointment_date", ""),
                    o.get("appointment_time", ""),
                    o.get("user_id", 0),
                    o.get("username") or "",
                    o.get("first_name") or "",
                    o.get("service", ""),
                    o.get("price", 0),
                    o.get("client_comment") or "",
                    "🎁 Акция" if o.get("is_promo") else "",
                ])
            ws.clear()
            ws.update(f"A1:I{len(values)}", values, value_input_option="RAW")
        except Exception as e:
            logger.exception("Не удалось сохранить историю заказов в таблицу: %s", e)

    def load_history(self) -> list:
        if not self._initialized:
            return []
        try:
            values = self._get_history_worksheet().get_all_values()
        except Exception as e:
            logger.exception("Не удалось прочитать историю заказов из таблицы: %s", e)
            return []
        result = []
        for row in values[1:]:
            if len(row) < 7:
                continue
            date_s = (row[0] or "").strip()
            time_s = (row[1] or "").strip()
            service = (row[5] or "").strip()
            if not (date_s and time_s and service):
                continue
            try:
                user_id = int(str(row[2]).strip() or 0)
            except ValueError:
                user_id = 0
            try:
                price = int(str(row[6]).strip() or 0)
            except ValueError:
                price = 0
            result.append({
                "date": date_s,
                "time": time_s,
                "user_id": user_id,
                "username": (row[3] or "").strip() or None,
                "first_name": (row[4] or "").strip() or None,
                "service": service,
                "price": price,
                "comment": (row[7] or "").strip() or None if len(row) > 7 else None,
                "promo": 1 if len(row) > 8 and (row[8] or "").strip() else 0,
            })
        return result

    def delete_order_row(self, date_time_label: str) -> bool:
        """
        Удаляет строку заказа из таблицы по метке даты-времени (столбец A).
        Поиск не зависит от номеров строк, поэтому остаётся точным даже после
        удаления других строк. Совпадение проверяется с точностью до пробелов/регистра.
        """
        if not self._initialized:
            return False

        def _norm(value: str) -> str:
            return "".join((value or "").split()).lower()

        try:
            all_values = self.worksheet.get_all_values()
            label = _norm(date_time_label)
            if not label:
                return False
            target = None
            for i, existing in enumerate(all_values, start=1):
                cell_a = existing[0] if existing else ""
                if _norm(cell_a) == label:
                    target = i
                    break
            if target is None:
                logger.warning("Строка для удаления не найдена: '%s'", date_time_label)
                return False
            self.worksheet.delete_rows(target)
            return True
        except Exception as e:
            logger.exception("Не удалось удалить строку из Google Sheets: %s", e)
            return False


gs_service = GoogleSheetsService()