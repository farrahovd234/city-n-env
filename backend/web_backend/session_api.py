"""HTTP routes for the interactive session lifecycle."""

import asyncio
import hmac
import os
import secrets
from datetime import datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import Header, Query, Request, Response

from .auth import account
from .game_contract import (
    ERROR_RESPONSES,
    EventPage,
    GameSnapshot,
    SetupSettings,
    scenario_contract,
    validate_setup_settings,
)
from .sessions import COOKIE, SESSION_TTL, GameSession, error, logger, now

ROOT_PATH = "/api/v1/games"
NOT_FOUND = "Партия не найдена."
GAME_OWNER_COOKIE = "city_n_game_owner"


class InteractiveGames:
    def __init__(self, factory, options, images, database=None):
        self.database = database
        self.factory, self.options, self.images = factory, options, images
        self.active: dict[str, asyncio.Task] = {}
        self.sessions: dict[str, GameSession] = {}
        self.owner_secret = secrets.token_bytes(32)
        self.model_request_lock = asyncio.Lock()

    async def shutdown(self):
        tasks = list(self.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.sessions.clear()

    def get(self, game_id, request):
        if self.database:
            return self.account_game(game_id, account(self.database, request)["id"])
        session = self.sessions.get(game_id)
        if session is None:
            return None
        if session.state["expires_at"] <= now().isoformat():
            del self.sessions[game_id]
            return None
        credentials = (
            request.cookies.get(name) for name in (COOKIE, GAME_OWNER_COOKIE)
        )
        if not any(
            value
            and hmac.compare_digest(
                session.record["owner"], sha256(value.encode()).hexdigest()
            )
            for value in credentials
        ):
            raise error(404, "GAME_NOT_FOUND", NOT_FOUND)
        return session

    def account_game(self, game_id, owner):
        try:
            game_id = UUID(game_id).hex
        except ValueError:
            return None
        session = self.sessions.get(game_id)
        if session and session.state["expires_at"] > now().isoformat():
            return session if owner == session.record["owner"] else None
        snapshot = self.database.game(owner, game_id)
        if not snapshot:
            return None
        session = self.new_account_game(game_id, owner)
        session.record["settings_saved"] = "start" in snapshot.pop("available_actions")
        if session.record["settings_saved"]:
            session.record["settings_revision"] = snapshot["last_event_id"]
        session.state.update(snapshot)
        if snapshot["status"] == "draft":
            session.state["expires_at"] = (now() + SESSION_TTL).isoformat()
            self.sessions[game_id] = session
        elif snapshot["status"] == "running":
            session.fail("GAME_EXPIRED", "Время партии истекло. Реплики сохранены в журнале.")
        return session

    def new_account_game(self, game_id, owner):
        session = GameSession(owner, game_id, self.images, options=self.options)
        session.save = lambda snapshot: self.database.save_game(owner, snapshot)
        return session

    def require(self, game_id, request):
        session = self.get(game_id, request)
        if session is None:
            raise error(404, "GAME_NOT_FOUND", NOT_FOUND)
        return session

    def create(self, request: Request, response: Response, key: str | None):
        key = require_key(key)
        cutoff = now().isoformat()
        expired = [
            game_id
            for game_id, session in self.sessions.items()
            if session.state["expires_at"] <= cutoff
        ]
        for game_id in expired:
            del self.sessions[game_id]
        if self.database:
            owner = account(self.database, request)["id"]
            digest = sha256(f"{owner}:{key}".encode()).hexdigest()
            game_id = UUID(hex=digest[:32], version=4).hex
            session = self.account_game(game_id, owner)
            if session is None:
                session = self.new_account_game(game_id, owner)
                session.save(session.public())
                self.sessions[game_id] = session
            response.headers["Location"] = f"{ROOT_PATH}/{game_id}"
            response.status_code = 201
            return session.public()

        # A retry of the first request can arrive without its Set-Cookie response.
        owner = request.cookies.get(COOKIE) or hmac.new(
            self.owner_secret, key.encode(), "sha256"
        ).hexdigest()
        digest = hmac.new(
            self.owner_secret, f"{owner}:{key}".encode(), "sha256"
        ).hexdigest()
        game_id = UUID(hex=digest[:32], version=4).hex
        owner_hash = sha256(owner.encode()).hexdigest()
        session = self.sessions.get(game_id)
        if session is None:
            session = GameSession(
                owner_hash, game_id, self.images, options=self.options
            )
            self.sessions[game_id] = session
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
            if self.active.get(game_id) is task:
                self.active.pop(game_id)

        task = asyncio.create_task(run())
        self.active[game_id] = task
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
    if games.database:
        @app.get(ROOT_PATH)
        def list_games(request: Request):
            owner = account(games.database, request)["id"]
            return games.database.games(owner)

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
            running.cancel()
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
        values, errors = validate_setup_settings(
            settings,
            fallback_scenario_id=session.current_scenario_id(),
        )
        if errors:
            raise error(422, "INVALID_SETTINGS", "Проверьте настройки ролей.", errors)
        session.state["settings"] = values
        session.state["scenario"] = scenario_contract(games.options, scenario_id=values["scenario_id"])
        session.record["settings_saved"] = True
        session.emit("settings.saved")
        session.record["settings_revision"] = session.state["last_event_id"]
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
        responses=ERROR_RESPONSES,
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

        result = session.command(require_key(key), "retry-result", None, apply)
        if started:
            games.launch(session, retry=True)
        return result
