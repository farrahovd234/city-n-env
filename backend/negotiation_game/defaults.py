"""Базовая конфигурация условий сценария, собираемая из levers.json и economy/config.json."""

from __future__ import annotations

import copy
from functools import lru_cache
import json
from pathlib import Path
from typing import Any

from economy import (
    ROLE_SHORT_LABELS,
    lever_cost_rub,
    lever_effects_for_value,
    load_economy_config,
    project_cost_rub,
)

LEVERS_CONFIG_PATH = Path(__file__).with_name("levers.json")
DEFAULT_PROJECT_COST = project_cost_rub()


@lru_cache(maxsize=1)
def _load_raw_levers() -> tuple[dict[str, Any], ...]:
    """Читает статические определения рычагов из levers.json."""
    return tuple(json.loads(LEVERS_CONFIG_PATH.read_text(encoding="utf-8")))


def _format_delta_millions(delta_m: int) -> str:
    if delta_m == 0:
        return "0 руб."
    sign = "+" if delta_m > 0 else "−"
    return f"{sign}{abs(delta_m)} млн руб."


def _format_role_deltas(effects: dict[str, int]) -> str:
    return ", ".join(
        f"{ROLE_SHORT_LABELS.get(role_id, role_id)} {_format_delta_millions(delta_m)}"
        for role_id, delta_m in effects.items()
    )


def format_lever_effect_hint(
    lever: dict[str, Any],
    *,
    lever_overrides: dict[str, Any] | None = None,
) -> str:
    """Формирует актуальную подсказку о денежном эффекте рычага из economy/config.json."""
    lever_id = lever["id"]
    if lever_overrides and lever_id in lever_overrides:
        spec = lever_overrides[lever_id]
    else:
        spec = load_economy_config().get("lever_effects", {}).get(lever_id, {})
    if not spec:
        return ""

    if "when_true" in spec:
        effects = lever_effects_for_value(lever_id, True, lever_overrides=lever_overrides)
        if not effects:
            return ""
        text = f"при включении: {_format_role_deltas(effects)}"
        if len(effects) >= 2:
            net = sum(effects.values())
            text += f" (итого в общую смету {_format_delta_millions(net)})"
        return text

    if "by_value" in spec:
        parts = []
        values = lever.get("allowed") or list(spec["by_value"].keys())
        for value in values:
            effects = lever_effects_for_value(lever_id, value, lever_overrides=lever_overrides)
            if effects:
                parts.append(f"при {value}: {_format_role_deltas(effects)}")
        return "; ".join(parts)

    if "interpolation" in spec:
        cfg = spec["interpolation"]
        points: list[int] = []
        for raw_point in (cfg.get("min_months"), cfg.get("baseline"), cfg.get("max_months")):
            if isinstance(raw_point, int) and raw_point not in points:
                points.append(raw_point)
        parts = []
        for point in points:
            effects = lever_effects_for_value(lever_id, point, lever_overrides=lever_overrides)
            text = _format_role_deltas(effects) if effects else "0"
            parts.append(f"{point} мес.: {text}")
        summary = "; ".join(parts)
        if lever_id == "timeline":
            summary += " (чем больше срок, тем больше бюджет холдинга для взноса в смету)"
        return summary

    return ""


def hydrate_lever(
    raw_lever: dict[str, Any],
    *,
    lever_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Обогащает статическое описание рычага актуальными цифрами из economy и оверрайдов сценария."""
    lever = copy.deepcopy(raw_lever)
    lever_id = lever["id"]
    lever["cost"] = lever_cost_rub(lever_id, lever_overrides=lever_overrides)

    effect_hint = format_lever_effect_hint(lever, lever_overrides=lever_overrides)
    if effect_hint:
        lever["effect_hint"] = effect_hint
        description = lever.get("description", "")
        lever["description"] = f"{description}; {effect_hint}" if description else effect_hint
    return lever


def get_default_levers(
    *,
    lever_overrides: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Возвращает свежий список рычагов со стоимостью и описаниями из economy и оверрайдов сценария."""
    return [hydrate_lever(raw_lever, lever_overrides=lever_overrides) for raw_lever in _load_raw_levers()]


def get_default_settings() -> dict[str, Any]:
    """Базовая конфигурация условий сценария."""
    return {
        "total_cost": project_cost_rub(),
        "levers": get_default_levers(),
    }
