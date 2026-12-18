"""Account endpoints for same-origin registration and login forms."""

import os
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import Request, Response
from pwdlib import PasswordHash
from pydantic import BaseModel, EmailStr, Field, field_validator

from .game_contract import RequestBody
from .sessions import error, now

COOKIE = "city_n_account"
SESSION_TTL = timedelta(days=7)


class Account(BaseModel):
    id: UUID
    name: str
    email: EmailStr


class Credentials(RequestBody):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class Registration(Credentials):
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=15, max_length=128)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value):
        return value.strip() if isinstance(value, str) else value


def account(database, request):
    token = request.cookies.get(COOKIE)
    user = database.account(token) if token else None
    if not user:
        raise error(401, "LOGIN_REQUIRED", "Войдите в аккаунт.")
    return user


def protect_origin(request):
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin and origin != str(request.base_url).rstrip("/")
    ):
        raise error(403, "ORIGIN_DENIED", "Запрос с другого сайта отклонён.")


def session_response(request, response, token):
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=request.url.scheme == "https" or os.getenv("CITY_N_SECURE_COOKIE") == "1",
        samesite="strict",
        max_age=int(SESSION_TTL.total_seconds()),
    )
    response.headers["Cache-Control"] = "no-store"


def register_auth_routes(app, database):
    passwords = PasswordHash.recommended()
    dummy_hash = passwords.hash(secrets.token_urlsafe(32))

    @app.post("/api/v1/auth/register", status_code=201, response_model=Account)
    def register(body: Registration, request: Request, response: Response):
        protect_origin(request)
        token = secrets.token_urlsafe(32)
        user = database.register(
            uuid4(), body.name, body.email.casefold(), passwords.hash(body.password),
            token, now() + SESSION_TTL,
        )
        if not user:
            raise error(409, "EMAIL_IN_USE", "Этот email уже зарегистрирован.")
        session_response(request, response, token)
        return user

    @app.post("/api/v1/auth/login", response_model=Account)
    def login(body: Credentials, request: Request, response: Response):
        protect_origin(request)
        user = database.credentials(body.email.casefold())
        valid = passwords.verify(body.password, user["password_hash"] if user else dummy_hash)
        if not user or not valid:
            raise error(401, "INVALID_CREDENTIALS", "Неверный email или пароль.")
        del user["password_hash"]
        token = secrets.token_urlsafe(32)
        database.insert_session(user["id"], token, now() + SESSION_TTL)
        session_response(request, response, token)
        return user

    @app.get("/api/v1/auth/me", response_model=Account)
    def me(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return account(database, request)

    @app.post("/api/v1/auth/logout", status_code=204)
    def logout(request: Request, response: Response):
        protect_origin(request)
        token = request.cookies.get(COOKIE)
        if token:
            database.logout(token)
        response.delete_cookie(COOKIE)
