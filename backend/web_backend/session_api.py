"""HTTP routes for the interactive session lifecycle."""

import asyncio
import hmac
import os
import sqlite3
from datetime import datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import Header, Query, Request, Response

from .game_contract import (
    ERROR_RESPONSES,
    ApiError,
    EventPage,
    GameSnapshot,
    SetupSettings,
    validate_setup_settings,
)
from .sessions import COOKIE, SESSION_TTL, GameSession, SessionStore, error, logger, now

ROOT_PATH = "/api/v1/games"
NOT_FOUND = "Партия не найдена."
GAME_OWNER_COOKIE = "city_n_game_owner"


class InteractiveGames:
    def __init__(self, runs, factory, options, images):
        self.runs, self.factory, self.options, self.images = (
            runs,
            factory,
            options,
            images,
        )
        self.active = {}
        self.store = None
        self.model_request_lock = asyncio.Lock()

    def initialize(self):
        self.store = SessionStore(self.runs)
        self.model_request_lock = asyncio.Lock()
        for record in self.store.recover():
            session = GameSession(self.store, record, self.images)
            if record["result_input"]:
                session.fail(
                    "RESULT_FAILED",
                    "Расчёт прерван перезапуском сервера. Повторите расчёт.",
                )
            else:
                session.fail("GAME_INTERRUPTED", "Игра прервана перезапуском сервера.")

    async def shutdown(self):
        tasks = [task for _, task in self.active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def get(self, game_id, request):
        if self.store is None:
            return None
        record = self.store.get(game_id)
        if record is None:
            return None
        credentials = (
            request.cookies.get(name) for name in (COOKIE, GAME_OWNER_COOKIE)
        )
        if not any(
            value
            and hmac.compare_digest(record["owner"], sha256(value.encode()).hexdigest())
            for value in credentials
        ):
            raise error(404, "GAME_NOT_FOUND", NOT_FOUND)
        self.store.flush_failure(record)
        active = self.active.get(game_id)
        if active and not active[1].done():
            return active[0]
        return GameSession(self.store, record, self.images, options=self.options)

    def require(self, game_id, request):
        session = self.get(game_id, request)
        if session is None:
            raise error(404, "GAME_NOT_FOUND", NOT_FOUND)
        return session

    def create(self, request: Request, response: Response, key: str | None):
        key = require_key(key)
        owner = request.cookies.get(COOKIE) or self.store.owner_token(key)
        digest = hmac.new(
            self.store.secret, f"{owner}:{key}".encode(), "sha256"
        ).hexdigest()
        game_id = UUID(hex=digest[:32], version=4).hex
        owner_hash = sha256(owner.encode()).hexdigest()
        existing = self.store.get(game_id)
        session = (
            GameSession(self.store, existing, self.images, options=self.options)
            if existing
            else GameSession.create(
                self.store, owner_hash, game_id, self.images, options=self.options
            )
        )
        location = f"{ROOT_PATH}/{game_id}"
        secure = (
            request.url.scheme == "https" or os.getenv("CITY_N_SECURE_COOKIE") == "1"
        )
        ttl = int(SESSION_TTL.total_seconds())
        response.set_cookie(
            COOKIE, owner, httponly=True, samesite="lax", secure=secure, max_age=ttl
        )
        # Concurrent first requests may set different browser owners. Retain access to each game.
        response.set_cookie(
            GAME_OWNER_COOKIE,
            owner,
            httponly=True,
            samesite="lax",
            secure=secure,
            max_age=ttl,
            path=location,
        )
        response.headers["Location"] = location
        response.status_code = 201
        return session.public()

    def launch(self, session, *, retry=False):
        game_id = session.state["game_id"]

        async def run():
            try:
                remaining = (
                    datetime.fromisoformat(session.state["expires_at"]) - now()
                ).total_seconds()
                async with asyncio.timeout(max(remaining, 0)):
                    if retry:
                        await session.calculate_result()
                    else:
                        await session.play(
                            self.factory,
                            self.options,
                            model_request_lock=self.model_request_lock,
                        )
            except Exception:
                logger.exception("Интерактивная партия %s прервана", game_id)
                session.fail()

        def finished(task):
            current = self.active.get(game_id)
            if current and current[1] is task:
                self.active.pop(game_id)

        task = asyncio.create_task(run())
        self.active[game_id] = session, task
        task.add_done_callback(finished)


def require_key(key):
    if not key or not 16 <= len(key) <= 128:
        raise error(
            422,
            "IDEMPOTENCY_KEY_REQUIRED",
            "Укажите Idempotency-Key длиной от 16 до 128 символов.",
        )
    return key


KeyHeader = Annotated[str | None, Header(alias="Idempotency-Key")]
SettingsRevisionHeader = Annotated[
    int | None, Header(alias="X-Settings-Revision", ge=0)
]


def register_session_routes(app, games):
    @app.post(
        ROOT_PATH,
        status_code=201,
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def create_game(request: Request, response: Response, key: KeyHeader = None):
        if (await request.body()).strip():
            raise error(
                422,
                "invalid_game_input",
                "Создание партии не принимает тело запроса. Настройки задаются через PUT settings.",
            )
        return games.create(request, response, key)

    @app.get(
        f"{ROOT_PATH}/{{game_id}}",
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def get_game(game_id: str, request: Request):
        return games.require(game_id, request).public()

    @app.post(
        f"{ROOT_PATH}/{{game_id}}/cancel",
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def cancel_game(game_id: str, request: Request, key: KeyHeader = None):
        session = games.require(game_id, request)
        cancelled = False

        def apply():
            nonlocal cancelled
            if session.state["status"] in {"completed", "failed"}:
                raise error(409, "GAME_ALREADY_FINISHED", "Партия уже завершена.")
            if session.state["status"] != "cancelled":
                session.state.update(
                    status="cancelled",
                    phase=None,
                    pause_state="none",
                    current_role_id=None,
                )
                session.emit("game.cancelled")
                cancelled = True
            return session.public()

        result = session.command(require_key(key), "cancel", None, apply)
        running = games.active.get(session.state["game_id"])
        if cancelled and running:
            running[1].cancel()
        return result

    @app.put(
        f"{ROOT_PATH}/{{game_id}}/settings",
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def save_settings(game_id: str, settings: SetupSettings, request: Request):
        session = games.require(game_id, request)
        if session.state["status"] != "draft":
            raise error(
                409, "SETTINGS_LOCKED", "Настройки зафиксированы после запуска."
            )
        values, errors = validate_setup_settings(settings)
        if errors:
            raise error(422, "INVALID_SETTINGS", "Проверьте настройки ролей.", errors)
        session.state["settings"] = values
        session.record["settings_saved"] = True
        session.emit("settings.saved")
        session.record["settings_revision"] = session.state["last_event_id"]
        session.save()
        return session.public()

    @app.post(
        f"{ROOT_PATH}/{{game_id}}/start",
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def start(
        game_id: str,
        request: Request,
        key: KeyHeader = None,
        settings_revision: SettingsRevisionHeader = None,
    ):
        key = require_key(key)
        session = games.require(game_id, request)
        started = False

        def apply():
            nonlocal started
            if (
                session.state["status"] == "cancelled"
                and session.state["phase"] is None
            ):
                raise error(409, "GAME_CANCELLED", "Партия отменена.")
            draft = session.state["status"] == "draft"
            if draft and not session.record.get("settings_saved"):
                raise error(
                    409, "SETTINGS_REQUIRED", "Сохраните настройки перед запуском игры."
                )
            if settings_revision is not None:
                current = session.record.get("settings_revision")
                if current is None:
                    current = next(
                        (
                            event["event_id"]
                            for event in reversed(session.record["events"])
                            if event["type"] == "settings.saved"
                        ),
                        None,
                    )
                if settings_revision != current:
                    message = "Настройки изменились в другой вкладке. " + (
                        "Нажмите «Готово», чтобы сохранить свою анкету."
                        if draft
                        else "Партия уже запущена с другой версией анкеты."
                    )
                    raise error(409, "SETTINGS_CHANGED", message)
            if draft:
                session.state.update(
                    status="running",
                    phase="positions",
                    scenario=session.draft_scenario(),
                )
                session.emit("phase.changed")
                started = True
            return session.public()

        result = session.command(key, "start", settings_revision, apply)
        if started:
            games.launch(session)
        return result

    @app.get(
        f"{ROOT_PATH}/{{game_id}}/events",
        response_model=EventPage,
        responses=ERROR_RESPONSES,
    )
    async def events(
        game_id: str, request: Request, after: Annotated[int, Query(ge=0)] = 0
    ):
        return games.require(game_id, request).event_page(after)

    async def set_pause(game_id, request, key, pause):
        session = games.require(game_id, request)

        def apply():
            if session.state["status"] != "running":
                raise error(409, "GAME_NOT_RUNNING", "Команда доступна во время игры.")
            old = session.state["pause_state"]
            value = ("requested" if session.in_step else "paused") if pause else "none"
            if pause and old != "none":
                value = old
            if old != value:
                session.state["pause_state"] = value
                session.emit("pause.changed")
            return session.public()

        return session.command(
            require_key(key), "pause" if pause else "continue", None, apply
        )

    @app.post(
        f"{ROOT_PATH}/{{game_id}}/pause",
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def pause(game_id: str, request: Request, key: KeyHeader = None):
        return await set_pause(game_id, request, key, True)

    @app.post(
        f"{ROOT_PATH}/{{game_id}}/continue",
        response_model=GameSnapshot,
        responses=ERROR_RESPONSES,
    )
    async def resume(game_id: str, request: Request, key: KeyHeader = None):
        return await set_pause(game_id, request, key, False)

    @app.post(
        f"{ROOT_PATH}/{{game_id}}/retry-result",
        response_model=GameSnapshot,
        responses={**ERROR_RESPONSES, 503: {"model": ApiError}},
    )
    async def retry_result(game_id: str, request: Request, key: KeyHeader = None):
        session = games.require(game_id, request)
        started = False

        def apply():
            nonlocal started
            if "retry_result" not in session.public()["available_actions"]:
                raise error(
                    409, "RESULT_RETRY_UNAVAILABLE", "Повтор расчёта недоступен."
                )
            session.state.update(
                status="running", phase="calculating_result", error=None
            )
            session.emit("phase.changed")
            started = True
            return session.public()

        try:
            result = session.command(require_key(key), "retry-result", None, apply)
        except sqlite3.Error:
            raise error(
                503,
                "STORAGE_UNAVAILABLE",
                "Хранилище недоступно. Повторите расчёт чуть позже.",
            ) from None
        if started:
            games.launch(session, retry=True)
        return result
