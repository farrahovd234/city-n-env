# Разработка

Обычный запуск описан в [README](../README.md). Здесь собраны сценарии для разработки и интеграции.

## Другой OpenAI-совместимый провайдер

В корневом `.env` задайте `CITY_N_LLM_BASE_URL`, `CITY_N_LLM_MODEL` и, если нужна авторизация, `CITY_N_LLM_API_KEY`. Адрес должен быть доступен из контейнера. Провайдер должен поддерживать Chat Completions и function calling.

```bash
docker compose -f compose.yaml -f compose.openai.yaml up --build
```

Остановить этот вариант можно командой `docker compose -f compose.yaml -f compose.openai.yaml down`. У обоих вариантов один том для партий. Переопределение требует Compose с поддержкой `!reset`. [Справка Docker](https://docs.docker.com/reference/compose-file/merge/#reset-value)

## Запуск без контейнеров

Понадобятся Python 3.12 и `uv`. Для GigaChat скопируйте [шаблон для локального шлюза](../backend/gpt2giga.env.example) в `backend/gpt2giga.env` и укажите там Authorization Key и scope. Команды для Windows, Linux и macOS одинаковые.

```bash
cd backend
uv run --locked --extra gigachat python -m web_backend --gigachat
```

Для прямого подключения вне Docker задайте `CITY_N_LLM_BASE_URL`, `CITY_N_LLM_MODEL` и, если нужна авторизация, `CITY_N_LLM_API_KEY` в `backend/.env`. Из папки `backend/` выполните `uv run --locked python -m web_backend`.

## API и состояние партии

- `POST /api/v1/games` с пустым телом и `Idempotency-Key` создаёт черновик. Сохраните cookie владельца из ответа.
- `PUT /api/v1/games/{game_id}/settings` принимает `{"mode":"automatic"}` или `{"mode":"manual","answers":{...}}`. Метаданные вопросов и границы ползунков приходят в snapshot.
- `POST /api/v1/games/{game_id}/start` запускает игру. Передайте `last_event_id` из ответа сохранения в заголовке `X-Settings-Revision`, чтобы запустить именно эту версию анкет. Устаревшая версия возвращает `409 SETTINGS_CHANGED`. При сетевом повторе используйте исходный `Idempotency-Key` и ту же ревизию.
- `GET /api/v1/games/{game_id}` возвращает snapshot. `GET /api/v1/games/{game_id}/events?after=<last_event_id>` отдаёт новые события. При `EVENT_CURSOR_EXPIRED` загрузите snapshot заново.
- После голосования `vote_summary.votes` содержит пять решений по порядку ролей; `comment` каждого решения хранит публичное объяснение голоса.
- `POST /api/v1/games/{game_id}/analysis` разбирает указанную в `role_id` сторону. `message_ids` ограничивает запрос выбранными репликами. `complete_from_journal` разрешает дополнить неудавшиеся оценки наблюдениями из журнала.
- `GET /api/v1/games/{game_id}/analysis/questionnaire/{role_id}` сопоставляет сохранённые ответы анкеты с итоговым протоколом и предлагает варианты на следующую партию.
- `POST /api/v1/games/{game_id}/retry-result` пересчитывает последствия по сохранённым голосам. При недоступной записи SQLite сервер возвращает `503 STORAGE_UNAVAILABLE`.

Сессии доступны семь суток и привязаны к cookie браузера. Сервер запускается с одним worker. После перезапуска доступны черновики и завершённые партии. Прерванные дебаты получают `GAME_INTERRUPTED`. Если голоса сохранены, расчёт последствий можно повторить.

Свободные инструкции из анкеты роли добавляются напрямую в её стратегию без предварительного разбора моделью. На переговорах модель генерирует ход и реплику за один вызов `PlayerTurn`. Протокол принимается большинством голосов (не менее 3 из 5), в том числе при дефиците сметы; на голосовании доступны `for`, `against` и `abstain`, а при соблюдении обязательных красных линий анкеты самой роли голос всегда выбирает модель.

Совещание состоит из пяти циклов: доклад одной роли, замечания четырёх остальных и единый ответ докладчика. В публичном сценарии `max_dialogue_messages` равно 30; настройки числа ходов и очередности торга больше не используются. Замечания не изменяют протокол, а докладчик может менять только собственные обязательства.

[Swagger UI](http://127.0.0.1:8000/docs) · [Контракт OpenAPI](../backend/web_backend/openapi.json)

## Настройки и диагностика

- При ошибке авторизации GigaChat проверьте `GIGACHAT_CREDENTIALS` и `GIGACHAT_SCOPE`. При ошибке подключения к другому провайдеру проверьте URL и доступность API из среды игры.
- `CITY_N_IMAGES=0` включает текстовый режим газеты. Для HTTPS за обратным прокси можно задать `CITY_N_SECURE_COOKIE=1`.
- `CITY_N_QA_CHROMIUM` позволяет указать путь к исполняемому файлу Chromium для браузерных проверок `python -m qa`.

## Проверки

Запустите из `backend/`. В офлайн-проверках ответы модели подменяются.

```bash
uv run --locked python -X utf8 -m unittest discover -s tests
uv run --locked --group qa python -X utf8 -m qa
```

Для живой проверки диалога на `GigaChat-3-Lightning` (нужен локальный `backend/gpt2giga.env`):

```bash
uv run --locked --group qa --extra gigachat python -X utf8 -m qa --live-only --gigachat --report <путь>.json
```

Прямые зависимости описаны в `backend/pyproject.toml`, версии зафиксированы в `backend/uv.lock`. Для установки используйте `uv sync --locked`, для добавления пакета — `uv add <пакет>` из `backend/`.
