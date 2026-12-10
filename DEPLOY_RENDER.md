# Деплой на Render (бесплатно)

## Статус: РАЗВЁРНУТО ✅

- Сервис: `nail-salon-bot` — https://nail-salon-bot-hg9q.onrender.com
- Health-check: https://nail-salon-bot-hg9q.onrender.com/health → `OK`
- Бот `@marupilitbot` запущен в облаке (long polling).
- Репозиторий: https://github.com/alienkalilinux/maru-pilit

> ⚠️ После первого деплоя токены GitHub/Render, которыми делились в чате,
> и токен бота из `.env.example` попали в публичную историю — их следует
> перевыпустить (отозвать) и обновить в Render → Environment.

## Что уже готово в проекте
- `Dockerfile` — образ с Python 3.12 и зависимостями.
- `server.py` — HTTP health-сервер + бот + self-ping (чтобы бесплатный инстанс не засыпал).
- `render.yaml` — Blueprint: web-сервис на free-плане, health-check `/health`.
- Восстановление заказов из Google-таблицы при старте (`services/recovery.py`).

## Шаги (один раз)

### 1. GitHub
1. Зарегистрируйтесь на https://github.com (если ещё нет аккаунта).
2. Create repository → имя `nail-salon-bot` → **Public** или **Private** → Create.
3. Пришлите агенту ссылку на репозиторий. Если готовы дать GitHub-токен
   (Settings → Developer settings → Personal access tokens → Fine-grained/Classic,
   права `repo`), агент сам запушит код.

Либо запушьте сами из папки проекта:
```
git remote add origin https://github.com/ВАШ_ЛОГИН/nail-salon-bot.git
git branch -M main
git push -u origin main
```

### 2. Render
1. Зарегистрируйтесь на https://render.com через GitHub (карта не нужна).
2. New → **Blueprint** → подключите GitHub → выберите репозиторий.
3. Render прочитает `render.yaml` и предложит создать сервис `nail-salon-bot`.
4. Заполните переменные окружения:

| Переменная | Значение |
|---|---|
| `BOT_TOKEN` | токен бота из `.env` |
| `ADMIN_ID_PREFIX` | `16` (уже в render.yaml) |
| `ADMIN_IDS` | ID админа из `.env` (например `1643723198`) |
| `GOOGLE_SHEETS_ID` | ID таблицы из `.env` |
| `GOOGLE_CREDENTIALS_JSON` | всё содержимое файла `credentials_b64.txt` (одна строка base64) |
| `DB_PATH` | `nail_salon.db` (уже в render.yaml) |

5. Deploy. Через 2-5 минут бот поднимется, в логах будет
   `Run polling for bot @marupilitbot`.

## Важно про базу данных
На free-плане Render диск временный: при перезапуске/редеплое файл SQLite
может обнулиться. Поэтому при каждом старте бот читает Google-таблицу и
восстанавливает из неё все заказы, которых нет в базе.

Ограничения такого восстановления:
- у восстановленных заказов нет Telegram `user_id` (в таблице его нет),
  поэтому клиент не увидит их в «Мои записи», но админ видит и может управлять;
- статусы заказов и заблокированные даты/часы в таблице не хранятся,
  поэтому после сброса базы они вернутся к значениям по умолчанию.

## Проверка после деплоя
1. `/start` в боте — приходит меню.
2. `/admin` — открывается админка.
3. Создайте тестовую запись — строка появится в Google-таблице.
4. Удалите её — строка исчезнет из таблицы.
