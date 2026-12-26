"""FastAPI entry point for the City N negotiation game."""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langchain_openai import ChatOpenAI

from scenarios import default_scenario_id, public_scenario_cards

from .analysis_api import register_analysis_routes
from .auth import protect_origin, register_auth_routes
from .database import Database
from .game_contract import ScenariosResponse
from .results import illustration
from .scenario import CONFIG, ROOT, game_settings, public_scenario
from .session_api import InteractiveGames, register_session_routes


def configured_model(role_id: str, temperature: float) -> ChatOpenAI:
    base_url = os.getenv("CITY_N_LLM_BASE_URL", "")
    model = os.getenv("CITY_N_LLM_MODEL") or CONFIG["model"]
    if not base_url:
        raise ValueError("Задайте CITY_N_LLM_BASE_URL.")
    return ChatOpenAI(
        base_url=base_url,
        model=model,
        temperature=temperature,
        api_key=os.getenv("CITY_N_LLM_API_KEY") or "local",
        max_retries=0,
    )


def create_app(
    *,
    model_factory=None,
    images=None,
    game_options=None,
) -> FastAPI:
    factory = model_factory or configured_model
    images = os.getenv("CITY_N_IMAGES", "1") == "1" if images is None else images
    options = {**CONFIG["game"], **(game_options or {})}
    game_settings(options)
    dsn = os.getenv("CITY_N_DATABASE_URL")
    database = Database(dsn) if dsn else None
    interactive = InteractiveGames(factory, options, images, database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            if database:
                database.start()
            yield
        finally:
            await interactive.shutdown()
            if database:
                database.pool.close()

    app = FastAPI(title="Город N", version="1.0.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        fields = [
            {"path": list(item["loc"][1:]), "message": item["msg"]}
            for item in exc.errors()
        ]
        return JSONResponse(
            {
                "code": "invalid_game_input",
                "message": "Проверьте поля запроса.",
                "field_errors": fields,
            },
            status_code=422,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse(
            exc.detail, status_code=exc.status_code, headers=exc.headers
        )

    @app.get("/api/v1/scenario")
    async def scenario():
        return public_scenario(options)

    @app.get("/api/v1/scenarios", response_model=ScenariosResponse)
    async def list_scenarios():
        return {
            "default_scenario": default_scenario_id(),
            "scenarios": public_scenario_cards(),
        }

    @app.get("/api/v1/illustrations/{outcome_id}.png", include_in_schema=False)
    async def get_illustration(outcome_id: str):
        path = illustration(outcome_id) if images else None
        if path is None:
            raise HTTPException(
                404,
                detail={
                    "code": "illustration_not_found",
                    "message": "Иллюстрация не найдена.",
                },
            )
        return FileResponse(path, media_type="image/png")

    if database:
        @app.middleware("http")
        async def game_access(request, call_next):
            if request.url.path.startswith("/api/v1/games"):
                try:
                    if request.method not in {"GET", "HEAD", "OPTIONS"}:
                        protect_origin(request)
                except HTTPException as exc:
                    return await http_error(request, exc)
                response = await call_next(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            return await call_next(request)

        register_auth_routes(app, database)

    register_session_routes(app, interactive)
    register_analysis_routes(app, interactive)
    frontend = ROOT.parent / "frontend"
    if frontend.is_dir():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app


app = create_app()
