"""Trusted server configuration for City N scenarios."""

import copy
import json
from pathlib import Path

from economy import project_cost_rub, role_budget_millions, role_targets
from negotiation_game.engine import validate_bargaining_config
from scenarios import (
    default_scenario_id,
    get_scenario,
    scenario_consequences_overrides,
    scenario_economy_preset,
    scenario_lever_overrides,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads(
    (Path(__file__).with_name("scenario.json")).read_text(encoding="utf-8")
)


def resolve_scenario_id(scenario_id: str | None = None) -> str:
    """Возвращает валидный идентификатор сценария (или базовый при None)."""
    resolved = str(scenario_id) if scenario_id else default_scenario_id()
    get_scenario(resolved)
    return resolved


def _hydrate_role(role: dict, *, preset_id: str) -> dict:
    """Подставляет бюджеты и целевые ориентиры роли из единого конфига экономики."""
    role_id = role["player_id"]
    budget = role_budget_millions(role_id, preset_id=preset_id)
    tokens = {"budget_millions": budget, **role_targets(role_id, preset_id=preset_id)}
    return {
        **role,
        "budget_millions": budget,
        "personal_context": role["personal_context"].format(**tokens),
        "personal_history": [item.format(**tokens) for item in role["personal_history"]],
        "prompt": role["prompt"].format(**tokens),
    }


def scenario_roles(scenario_id: str | None = None) -> list[dict]:
    """Возвращает профили 5 ролей с бюджетами и ориентирами выбранного сценария."""
    resolved = resolve_scenario_id(scenario_id)
    preset_id = scenario_economy_preset(resolved)
    return [_hydrate_role(role, preset_id=preset_id) for role in CONFIG["roles"]]


ROLES = scenario_roles()
ROLE_IDS = {role["player_id"] for role in ROLES}
SCENARIO_OPTION_KEYS = frozenset({"max_rounds", "bargaining_order"})


def max_dialogue_messages(max_bargaining_turns: int) -> int:
    # Phase 1 (positions) + Phase 2 (negotiation) + Phase 3 (amendments).
    return 2 * len(ROLES) + max_bargaining_turns


def game_settings(overrides: dict | None = None, *, scenario_id: str | None = None) -> dict:
    resolved = resolve_scenario_id(scenario_id)
    preset_id = scenario_economy_preset(resolved)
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
    settings = {
        "scenario_id": resolved,
        "max_rounds": max_rounds,
        "bargaining_order": bargaining_order,
        "components": [
            {
                "id": "reconstruction",
                "name": "Реконструкция очистных",
                "cost": int(project_cost_rub(preset_id)),
            },
        ],
    }
    lever_overrides = scenario_lever_overrides(resolved)
    consequences_overrides = scenario_consequences_overrides(resolved)
    if lever_overrides:
        settings["lever_effect_overrides"] = copy.deepcopy(lever_overrides)
    if consequences_overrides:
        settings["consequences_overrides"] = copy.deepcopy(consequences_overrides)
    return settings


def split_game_options(options: dict | None = None, *, scenario_id: str | None = None) -> tuple[dict, dict]:
    merged = options or {}
    settings = game_settings(merged, scenario_id=scenario_id)
    engine_options = {
        key: value for key, value in merged.items() if key not in SCENARIO_OPTION_KEYS
    }
    return settings, engine_options


def public_scenario(overrides: dict | None = None, *, scenario_id: str | None = None) -> dict:
    resolved = resolve_scenario_id(scenario_id)
    scenario_meta = get_scenario(resolved)
    settings = game_settings(overrides, scenario_id=resolved)
    roles = scenario_roles(resolved)
    max_bargaining_turns = settings["max_rounds"]
    return {
        "scenario_id": resolved,
        "scenario_title": str(scenario_meta["title"]),
        "title": f"Город N — {scenario_meta['title']}",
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
            for row in roles
        ],
        "total_cost_rub": sum(item["cost"] for item in settings["components"]),
        "max_bargaining_turns": max_bargaining_turns,
        "max_dialogue_messages": max_dialogue_messages(max_bargaining_turns),
    }


def game_profiles(strategies, model_factory, *, scenario_id: str | None = None) -> list[dict]:
    """Собирает игровые профили для LLM (без UI-брифингов, прологов и KPI-правил сценария)."""
    roles = scenario_roles(scenario_id)
    profiles = []
    for role in roles:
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
