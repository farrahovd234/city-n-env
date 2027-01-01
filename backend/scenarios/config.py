"""Загрузка, валидация и доступ к карточкам сценариев из catalog.json."""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
from typing import Any

from economy.config import all_budgets_millions, list_presets, load_economy_config, project_cost_millions

CATALOG_PATH = Path(__file__).with_name("catalog.json")
CONSEQUENCES_CONFIG_PATH = Path(__file__).resolve().parents[1] / "consequences_model" / "config.json"
KNOWN_ROLES = frozenset(
    {
        "city_administration",
        "industrial_holding",
        "regional_government",
        "city_residents",
        "environmental_ngo",
    }
)
ALLOWED_RULE_TYPES = frozenset({"remaining_multiplier", "condition_delta", "metric_share_delta"})
ALLOWED_OPS = frozenset({"==", "!=", "<", "<=", ">", ">="})
ALLOWED_LEVER_EFFECT_KEYS = frozenset({"when_true", "by_value", "interpolation"})
KNOWN_KPI_METRICS = frozenset(
    {
        "accepted",
        "commissioned",
        "net_migration",
        "city_capital_pct",
        "city_capital_delta_mln",
        "guilt",
        "ovos_level",
        "plant_mode_70",
        "water_supply",
        "open_sensors",
        "public_oversight",
        "pdk_plan",
        "pdk_breached",
        "protest_moratorium",
        "has_ndt",
        "deaths",
        "lost_health",
        "paid_ratio",
        "paid_role_mln",
        "esg_delta_mln",
        "governor_status",
        "mayor_status",
        "support_residents",
        "repeat_accident_risk_pct",
        "repeat_accident_occurred",
    }
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_override_keys(
    scenario_id: str,
    base: dict[str, Any],
    overrides: dict[str, Any],
    path: str = "",
) -> None:
    for key, value in overrides.items():
        current = f"{path}.{key}" if path else key
        if key not in base:
            raise ValueError(f"Сценарий {scenario_id!r}: неизвестный ключ consequences_overrides {current!r}.")
        if isinstance(value, dict) and isinstance(base[key], dict):
            _validate_override_keys(scenario_id, base[key], value, current)


def _validate_lever_overrides(scenario_id: str, overrides: dict[str, Any]) -> None:
    known_levers = set(load_economy_config().get("lever_effects", {}).keys())
    for lever_id, spec in overrides.items():
        if lever_id not in known_levers:
            raise ValueError(f"Сценарий {scenario_id!r}: неизвестный рычаг в lever_effect_overrides: {lever_id!r}.")
        if not isinstance(spec, dict) or (spec and not (set(spec.keys()) <= ALLOWED_LEVER_EFFECT_KEYS)):
            raise ValueError(
                f"Сценарий {scenario_id!r}: некорректная структура lever_effect_overrides[{lever_id!r}]."
            )
        if "when_true" in spec:
            if not isinstance(spec["when_true"], dict):
                raise ValueError(f"Сценарий {scenario_id!r}: when_true для {lever_id!r} должен быть словарём.")
            for role_id, delta in spec["when_true"].items():
                if role_id not in KNOWN_ROLES or not _is_number(delta):
                    raise ValueError(
                        f"Сценарий {scenario_id!r}: некорректный эффект when_true для {lever_id!r}: {role_id!r}={delta!r}."
                    )
        if "by_value" in spec:
            if not isinstance(spec["by_value"], dict):
                raise ValueError(f"Сценарий {scenario_id!r}: by_value для {lever_id!r} должен быть словарём.")
            for effects in spec["by_value"].values():
                if not isinstance(effects, dict):
                    raise ValueError(f"Сценарий {scenario_id!r}: значения by_value для {lever_id!r} должны быть словарями.")
                for role_id, delta in effects.items():
                    if role_id not in KNOWN_ROLES or not _is_number(delta):
                        raise ValueError(
                            f"Сценарий {scenario_id!r}: некорректный эффект by_value для {lever_id!r}: {role_id!r}={delta!r}."
                        )
        if "interpolation" in spec:
            cfg = spec["interpolation"]
            required = {"role_id", "baseline", "min_months", "min_delta", "max_months", "max_delta"}
            if not isinstance(cfg, dict) or not required <= set(cfg.keys()) or cfg["role_id"] not in KNOWN_ROLES:
                raise ValueError(f"Сценарий {scenario_id!r}: некорректная interpolation для {lever_id!r}.")


def _validate_clause(scenario_id: str, rule_id: str, clause: dict[str, Any]) -> None:
    if not isinstance(clause, dict) or not {"metric", "op", "value"} <= set(clause):
        raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: некорректное условие {clause!r}")
    if clause["metric"] not in KNOWN_KPI_METRICS:
        raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: неизвестная метрика {clause['metric']!r}")
    if clause["op"] not in ALLOWED_OPS:
        raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: неизвестный оператор {clause['op']!r}")


def _validate_catalog(catalog: dict[str, Any]) -> None:
    scenarios = catalog.get("scenarios")
    if not isinstance(scenarios, dict) or not scenarios:
        raise ValueError("В catalog.json должен быть непустой словарь scenarios.")
    default_id = catalog.get("default_scenario")
    if default_id not in scenarios:
        raise ValueError(f"default_scenario {default_id!r} отсутствует в scenarios.")

    order = catalog.get("order")
    if order is not None:
        if not isinstance(order, list) or len(order) != len(set(order)) or set(order) != set(scenarios.keys()):
            raise ValueError("Поле order в catalog.json должно без дубликатов перечислять все сценарии.")

    known_presets = set(list_presets().keys())
    base_model_cfg = json.loads(CONSEQUENCES_CONFIG_PATH.read_text(encoding="utf-8"))
    for scenario_id, item in scenarios.items():
        preset_id = item.get("economy_preset_id")
        if preset_id not in known_presets:
            raise ValueError(f"Сценарий {scenario_id!r}: неизвестный economy_preset_id {preset_id!r}.")
        lever_overrides = item.get("lever_effect_overrides") or {}
        if not isinstance(lever_overrides, dict):
            raise ValueError(f"Сценарий {scenario_id!r}: lever_effect_overrides должен быть словарём.")
        _validate_lever_overrides(scenario_id, lever_overrides)
        consequences_overrides = item.get("consequences_overrides") or {}
        if not isinstance(consequences_overrides, dict):
            raise ValueError(f"Сценарий {scenario_id!r}: consequences_overrides должен быть словарём.")
        _validate_override_keys(scenario_id, base_model_cfg, consequences_overrides)
        briefings = item.get("role_briefings", {})
        if set(briefings.keys()) != KNOWN_ROLES:
            raise ValueError(f"Сценарий {scenario_id!r}: role_briefings должен содержать ровно 5 ролей.")
        seen_rule_ids: set[str] = set()
        for rule in item.get("kpi_rules", []):
            rule_id = rule.get("id")
            if not rule_id or rule_id in seen_rule_ids:
                raise ValueError(f"Сценарий {scenario_id!r}: дублирующийся или пустой id правила {rule_id!r}.")
            seen_rule_ids.add(rule_id)
            if rule.get("role_id") not in KNOWN_ROLES:
                raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: неизвестная роль {rule.get('role_id')!r}.")
            rule_type = rule.get("type")
            if rule_type not in ALLOWED_RULE_TYPES:
                raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: неизвестный тип {rule_type!r}.")
            if rule_type == "condition_delta":
                if not _is_number(rule.get("delta_mln")):
                    raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: требуется числовой delta_mln.")
                for group in ("all", "any"):
                    for clause in rule.get(group, []):
                        _validate_clause(scenario_id, rule_id, clause)
                if not rule.get("all") and not rule.get("any"):
                    raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: требуется непустое условие all/any.")
            elif rule_type == "remaining_multiplier":
                if not _is_number(rule.get("multiplier")):
                    raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: требуется числовой multiplier.")
                if rule.get("cap_mln") is not None and not _is_number(rule.get("cap_mln")):
                    raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: cap_mln должен быть числом.")
            elif rule_type == "metric_share_delta":
                if rule.get("metric") not in KNOWN_KPI_METRICS:
                    raise ValueError(
                        f"Сценарий {scenario_id!r}, правило {rule_id!r}: неизвестная метрика {rule.get('metric')!r}."
                    )
                if not _is_number(rule.get("multiplier")):
                    raise ValueError(f"Сценарий {scenario_id!r}, правило {rule_id!r}: требуется числовой multiplier.")


@lru_cache(maxsize=1)
def load_scenarios_catalog() -> dict[str, Any]:
    """Загружает и валидирует catalog.json."""
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    _validate_catalog(catalog)
    return catalog


def default_scenario_id() -> str:
    """Идентификатор сценария по умолчанию."""
    return str(load_scenarios_catalog()["default_scenario"])


def scenario_order() -> list[str]:
    """Порядок карточек сценариев для отображения в интерфейсе."""
    catalog = load_scenarios_catalog()
    order = catalog.get("order")
    if isinstance(order, list) and order:
        return [str(item) for item in order if item in catalog["scenarios"]]
    return list(catalog["scenarios"].keys())


def list_scenarios() -> dict[str, dict[str, Any]]:
    """Возвращает копию словаря всех сценариев."""
    return deepcopy(load_scenarios_catalog()["scenarios"])


def get_scenario(scenario_id: str | None = None) -> dict[str, Any]:
    """Возвращает конфигурацию сценария (или базового при scenario_id=None)."""
    catalog = load_scenarios_catalog()
    key = scenario_id or catalog["default_scenario"]
    if key not in catalog["scenarios"]:
        raise KeyError(f"Неизвестный сценарий: {key!r}")
    return deepcopy(catalog["scenarios"][key])


def scenario_economy_preset(scenario_id: str | None = None) -> str:
    """ID экономического пресета для указанного сценария."""
    return str(get_scenario(scenario_id)["economy_preset_id"])


def scenario_lever_overrides(scenario_id: str | None = None) -> dict[str, Any]:
    """Переопределения стоимостей рычагов для указанного сценария."""
    return deepcopy(get_scenario(scenario_id).get("lever_effect_overrides") or {})


def scenario_consequences_overrides(scenario_id: str | None = None) -> dict[str, Any]:
    """Переопределения весов и порогов модели последствий для указанного сценария."""
    return deepcopy(get_scenario(scenario_id).get("consequences_overrides") or {})


def scenario_kpi_rules(scenario_id: str | None = None) -> list[dict[str, Any]]:
    """Декларативные правила сценарного влияния на KPI ролей."""
    return deepcopy(get_scenario(scenario_id).get("kpi_rules") or [])


def public_scenario_card(scenario_id: str | None = None) -> dict[str, Any]:
    """Публичная карточка сценария для UI (пролог, бюджеты, условия, брифинги ролей)."""
    item = get_scenario(scenario_id)
    preset_id = str(item["economy_preset_id"])
    budgets = all_budgets_millions(preset_id)
    return {
        "id": str(item["id"]),
        "title": str(item["title"]),
        "tagline": str(item["tagline"]),
        "difficulty": str(item["difficulty"]),
        "difficulty_label": str(item["difficulty_label"]),
        "prologue_ui": str(item["prologue_ui"]),
        "dilemma_ui": str(item["dilemma_ui"]),
        "economy_preset_id": preset_id,
        "project_cost_millions": project_cost_millions(preset_id),
        "budgets_millions": budgets,
        "total_reserves_millions": sum(budgets.values()),
        "aggravating_conditions_ui": list(item.get("aggravating_conditions_ui") or []),
        "role_briefings": deepcopy(item["role_briefings"]),
    }


def public_scenario_cards() -> list[dict[str, Any]]:
    """Возвращает упорядоченный список всех публичных карточек сценариев."""
    return [public_scenario_card(scenario_id) for scenario_id in scenario_order()]
