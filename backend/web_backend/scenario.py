"""Trusted server configuration for the City N scenario."""

import base64
import hashlib
import json
import logging
import zlib
from functools import lru_cache
from pathlib import Path

from negotiation_game.engine import search_enabled, validate_bargaining_config

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads(
    (Path(__file__).with_name("scenario.json")).read_text(encoding="utf-8")
)
ROLES = CONFIG["roles"]
ROLE_IDS = {role["player_id"] for role in ROLES}
SCENARIO_OPTION_KEYS = frozenset({"max_rounds", "bargaining_order"})
logger = logging.getLogger(__name__)


def max_dialogue_messages(max_bargaining_turns: int) -> int:
    # Phase 1 (positions) + Phase 2 (negotiation) + Phase 3 (amendments).
    return 2 * len(ROLES) + max_bargaining_turns


def game_settings(overrides: dict | None = None) -> dict:
    raw = CONFIG["settings"]
    overrides = overrides or {}
    raw_turns = (
        overrides["max_rounds"] if "max_rounds" in overrides else raw["max_rounds"]
    )
    raw_order = (
        overrides["bargaining_order"]
        if "bargaining_order" in overrides
        else raw["bargaining_order"]
    )
    max_rounds, bargaining_order = validate_bargaining_config(raw_turns, raw_order)
    return {
        "max_rounds": max_rounds,
        "bargaining_order": bargaining_order,
        "components": [
            {
                "id": "water_supply",
                "name": "Вода и заморозка тарифов",
                "cost": raw["water_cost"] * 1_000_000,
            },
            {
                "id": "independent_monitoring",
                "name": "Независимый мониторинг",
                "cost": raw["monitoring_cost"] * 1_000_000,
            },
            {
                "id": "reconstruction",
                "name": "Реконструкция очистных",
                "cost": raw["reconstruction_cost"] * 1_000_000,
            },
        ],
    }


def split_game_options(options: dict | None = None) -> tuple[dict, dict]:
    merged = options or {}
    settings = game_settings(merged)
    engine_options = {
        key: value for key, value in merged.items() if key not in SCENARIO_OPTION_KEYS
    }
    return settings, engine_options


def public_scenario(overrides: dict | None = None) -> dict:
    settings = game_settings(overrides)
    max_bargaining_turns = settings["max_rounds"]
    return {
        "title": "Ситуация в городе N",
        "briefing": (
            "После аварии на предприятии холдинга река загрязнена. Пять сторон обсуждают "
            "восстановление очистных и безопасную воду для жителей."
        ),
        "roles": [
            {
                "id": row["player_id"],
                "name": row["player_name"],
                "interest": row["motivation"],
            }
            for row in ROLES
        ],
        "total_cost_rub": sum(item["cost"] for item in settings["components"]),
        "max_bargaining_turns": max_bargaining_turns,
        "max_dialogue_messages": max_dialogue_messages(max_bargaining_turns),
    }


def game_profiles(strategies, model_factory) -> list[dict]:
    profiles = []
    for role in ROLES:
        role_id, name = role["player_id"], role["player_name"]
        prompt = strategies.get(role_id, role["prompt"]).strip()
        context = role["personal_context"].strip()
        if not context:
            context = prompt or f"Вы представляете {name} в переговорах."
        elif prompt and context != prompt:
            context = f"{context}\n\n### Стратегия и инструкции:\n{prompt}"
        profiles.append(
            {
                "id": role_id,
                "name": name,
                "budget": role["budget_millions"] * 1_000_000,
                "expected_own_share": role["expected_own_share"],
                "desired_responsible": role["desired_responsible"],
                "personal_context": context,
                "motivation": role["motivation"],
                "personal_history": role["personal_history"],
                "prompt": prompt,
                "llm": model_factory(role_id, role["temperature"]),
            }
        )
    return profiles
