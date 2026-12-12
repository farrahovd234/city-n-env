"""FastAPI entry point for the City N negotiation game."""

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langchain_openai import ChatOpenAI

from .analysis_api import register_analysis_routes
from .judge_api import register_judge_routes
from .results import illustration
from .scenario import CONFIG, ROOT, build_rag, game_settings, public_scenario
from .session_api import InteractiveGames, register_session_routes


def configured_model(role_id: str, temperature: float) -> ChatOpenAI:
    base_url = os.getenv("CITY_N_LLM_BASE_URL", "")
    model = os.getenv("CITY_N_LLM_MODEL") or CONFIG["model"]
    if not base_url:
        raise ValueError("Задайте CITY_N_LLM_BASE_URL.")
    return ChatOpenAI(base_url=base_url, model=model, temperature=temperature,
                      api_key=os.getenv("CITY_N_LLM_API_KEY") or "local", max_retries=0)


def create_app(*, runs_dir=None, model_factory=None, images=None, embedding_base_url=None,
               embedding_api_key=None, game_options=None) -> FastAPI:
    runs = Path(runs_dir or os.getenv("CITY_N_RUNS_DIR") or ROOT / "games" / "web").expanduser().resolve()
    factory = model_factory or configured_model
    images = os.getenv("CITY_N_IMAGES", "1") == "1" if images is None else images
    embedding_url = os.getenv("CITY_N_EMBEDDING_BASE_URL", "") if embedding_base_url is None else embedding_base_url
    embedding_key = os.getenv("CITY_N_EMBEDDING_API_KEY", "") if embedding_api_key is None else embedding_api_key
    options = {**CONFIG["game"], **(game_options or {})}
    game_settings(options)
    interactive = InteractiveGames(runs, factory, options, images)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.rag = build_rag(runs, embedding_url, embedding_key)
        interactive.initialize(app.state.rag)
        try:
            yield
        finally:
            await interactive.shutdown()

    app = FastAPI(title="Город N", version="1.0.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        fields = [{"path": list(item["loc"][1:]), "message": item["msg"]} for item in exc.errors()]
        return JSONResponse({"code": "invalid_game_input",
                             "message": "Проверьте поля запроса.", "field_errors": fields}, status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse(exc.detail, status_code=exc.status_code, headers=exc.headers)

    @app.get("/api/v1/scenario")
    async def scenario():
        return public_scenario(options)

    @app.get("/api/v1/scenario/ideals")
    async def scenario_ideals():
        root = Path(__file__).parent
        return {key: json.loads((root / f"ideal_questionaries_{key}.json").read_text(encoding="utf-8-sig"))
                for key in ("greed", "concession")}

    @app.get("/api/v1/illustrations/{outcome_id}.png", include_in_schema=False)
    async def get_illustration(outcome_id: str):
        path = illustration(outcome_id) if images else None
        if path is None:
            raise HTTPException(404, detail={"code": "illustration_not_found", "message": "Иллюстрация не найдена."})
        return FileResponse(path, media_type="image/png")

    register_session_routes(app, interactive)
    register_analysis_routes(app, interactive)
    register_judge_routes(app, interactive)
    frontend = ROOT.parent / "frontend"
    if frontend.is_dir():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app


app = create_app()
