# Разработка

Обычный запуск описан в [README](README.md). Команды ниже выполняются из корня проекта.

## Другой OpenAI-совместимый провайдер

В корневом `.env` задайте `CITY_N_LLM_BASE_URL`, `CITY_N_LLM_MODEL` и, если нужна авторизация, `CITY_N_LLM_API_KEY`. Адрес должен быть доступен из контейнера. Провайдер должен поддерживать Chat Completions и function calling.

```bash
docker compose -f compose.yaml -f compose.openai.yaml up --build
```

Остановить этот вариант можно командой `docker compose -f compose.yaml -f compose.openai.yaml down`. Переопределение требует Compose с поддержкой `!reset`. [Справка Docker](https://docs.docker.com/reference/compose-file/merge/#reset-value)

## Запуск без контейнеров

Понадобятся Python 3.12 и `uv`. Для GigaChat скопируйте [шаблон для локального шлюза](gpt2giga.env.example) в `gpt2giga.env` в корне проекта и укажите там Authorization Key и scope. Команды для Windows, Linux и macOS одинаковые.

```bash
uv run --locked --directory backend --extra gigachat python -m web_backend --gigachat
```

Для прямого подключения вне Docker задайте `CITY_N_LLM_BASE_URL`, `CITY_N_LLM_MODEL` и, если нужна авторизация, `CITY_N_LLM_API_KEY` в корневом `.env`.

```bash
uv run --locked --directory backend python -m web_backend
```

`--directory backend` задаёт рабочий каталог Python. `uv` находит `pyproject.toml` и `uv.lock` в родительском каталоге.

## API и состояние партии

- `POST /api/v1/games` с пустым телом и `Idempotency-Key` создаёт черновик. При включённом PostgreSQL партия привязывается к аккаунту. В локальном гостевом режиме сохраните cookie владельца из ответа.
- `PUT /api/v1/games/{game_id}/settings` принимает `{"mode":"automatic"}` или `{"mode":"manual","answers":{...}}`. Метаданные вопросов и границы ползунков приходят в snapshot.
- `POST /api/v1/games/{game_id}/start` запускает игру. Передайте `last_event_id` из ответа сохранения в заголовке `X-Settings-Revision`, чтобы запустить именно эту версию анкет. Устаревшая версия возвращает `409 SETTINGS_CHANGED`. При сетевом повторе используйте исходный `Idempotency-Key` и ту же ревизию.
- `GET /api/v1/games/{game_id}` возвращает snapshot. `GET /api/v1/games/{game_id}/events?after=<last_event_id>` отдаёт новые события. При `EVENT_CURSOR_EXPIRED` загрузите snapshot заново.
- `POST /api/v1/games/{game_id}/analysis` разбирает указанную в `role_id` сторону. `message_ids` ограничивает запрос выбранными репликами. `complete_from_journal` разрешает дополнить неудавшиеся оценки наблюдениями из журнала.
- `GET /api/v1/games/{game_id}/analysis/questionnaire/{role_id}` сопоставляет сохранённые ответы анкеты с итоговым протоколом и предлагает варианты на следующую партию.
- `POST /api/v1/games/{game_id}/retry-result` пересчитывает последствия по голосам текущей сессии.

Compose задаёт `CITY_N_DATABASE_URL` и включает регистрацию по имени, email и паролю. При запуске сервер применяет SQL-миграции из `backend/web_backend/migrations`. Без этой переменной сервер запускает гостевой режим с партиями в памяти.

В PostgreSQL `users` содержит имя, email и хеш пароля Argon2id. `auth_sessions` содержит хеш случайного идентификатора сессии и дату истечения. `games` привязывает партию к владельцу и хранит снимок состояния и массив всех видимых реплик в `messages JSONB`. История владельца доступна через `GET /api/v1/games`. Сохранённый черновик можно открыть после перезапуска. У прерванной активной партии доступны журнал и последний снимок, а выполнение текущего хода прекращается.

Свободные инструкции из анкеты роли добавляются напрямую в её стратегию без предварительного разбора моделью. На переговорах модель генерирует ход и реплику за один вызов `PlayerTurn`. Протокол принимается большинством голосов (не менее 3 из 5), в том числе при дефиците сметы; на голосовании доступны `for`, `against` и `abstain`, а при соблюдении обязательных красных линий анкеты самой роли голос всегда выбирает модель.

[Swagger UI](http://127.0.0.1:8000/docs) · [Контракт OpenAPI](backend/web_backend/openapi.json)

## Настройки и диагностика

- При ошибке авторизации GigaChat проверьте `GIGACHAT_CREDENTIALS` и `GIGACHAT_SCOPE`. При ошибке подключения к другому провайдеру проверьте URL и доступность API из среды игры.
- `CITY_N_IMAGES=0` включает текстовый режим газеты. Для HTTPS за обратным прокси можно задать `CITY_N_SECURE_COOKIE=1`.
- `CITY_N_QA_CHROMIUM` позволяет указать путь к исполняемому файлу Chromium для браузерных проверок `python -m qa`.

## Проверки

Эти команды требуют каталогов `backend/tests/` и `backend/qa/` соответственно. В офлайн-проверках ответы модели подменяются.

```bash
uv run --locked --directory backend python -X utf8 -m unittest discover -s tests
uv run --locked --directory backend --group qa python -X utf8 -m qa
```

Для живой проверки диалога на `GigaChat-3-Lightning` нужен `gpt2giga.env` в корне проекта.

```bash
uv run --locked --directory backend --group qa --extra gigachat python -X utf8 -m qa --live-only --gigachat --report <путь>.json
```

Прямые зависимости описаны в [pyproject.toml](pyproject.toml), версии зафиксированы в [uv.lock](uv.lock). Для установки используйте `uv sync --locked`, для добавления пакета — `uv add <пакет>`.
