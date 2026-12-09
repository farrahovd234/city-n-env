# AGENTS.md

## Карта и документы

- **Код:** клиент — `frontend/`; API и сессии — `backend/web_backend/`; движок переговоров — `backend/negotiation_game/`; расчёт исходов — `backend/consequences_model/`; тесты — `backend/tests/`; QA-прогоны — `backend/qa/`.
- **Глоссарий:** перед именованием сущностей игры в коде, API, UI и текстах открой `../GLOSSARY.md`.
- **ADR:** перед изменением генерации хода, промптов, доставки реплик или режимов создания партии прочитай `../docs/adr/0006-single-llm-call-per-turn.md` и `../docs/adr/0007-single-questionnaire-mode.md`; перед другими архитектурными решениями сверь `../docs/adr/`.
- **Запуск и контракт API:** перед изменением эндпоинтов, переменных окружения или Docker-запуска сверь `docs/development.md` и `backend/web_backend/openapi.json`.
- **Трекер задач:** работая в родительском репозитории `environmental_game`, ищи спеки и тикеты в `../.scratch/<фича>/` (правила — в `../docs/agents/issue-tracker.md`).

## Проверки

Команды запускаются из `backend/`. В офлайн-тестах ответы модели подменяются.

- **Полный офлайн-набор тестов:**
  ```bash
  uv run --locked python -X utf8 -m unittest discover -s tests
  ```
- **Один тестовый файл** (общие хелперы лежат в `tests/`):
  ```bash
  PYTHONPATH=.:tests uv run --locked python -X utf8 -m unittest tests/<файл>.py
  ```
- **Полный офлайн-прогон QA** (тесты бэкенда + матрица правил большинства и модели последствий v4 + браузерный прогон Playwright):
  ```bash
  uv run --locked --group qa python -X utf8 -m qa
  ```
- **Живой прогон QA на `GigaChat-3-Lightning`** (4 анкетных сценария с локальным шлюзом `gpt2giga` и отчётом):
  ```bash
  uv run --locked --group qa --extra gigachat python -X utf8 -m qa --live-only --gigachat --report <путь>.json
  ```
- **Живой запуск на GigaChat** (нужен локальный `backend/gpt2giga.env` и при необходимости `backend/.env.ca-bundle.pem`):
  ```bash
  uv run --locked --extra gigachat python -m web_backend --gigachat
  ```

После изменений в промптах, генерации хода, порядке торга или голосовании сравни живой прогон на `GigaChat-3-Lightning` до и после правки на сопоставимых анкетах: проверь связность реплик, отсутствие повторов, голоса и исход.

## Границы

- Веди работу в локальной ветке; пуш и обновление `origin/main` выполняй только по явному запросу пользователя.
