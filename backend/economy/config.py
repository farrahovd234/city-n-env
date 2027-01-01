"""Загрузка конфигурации экономики и доступ к параметрам сметы и пресетов."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any

MILLION = 1_000_000
CONFIG_PATH = Path(__file__).with_name("config.json")

LEVER_OWNERS = {
    "guilt": "regional_government",
    "plant_mode": "industrial_holding",
    "timeline": "industrial_holding",
    "tariffs_freeze": "city_administration",
    "tax_relief": "regional_government",
    "open_sensors": "environmental_ngo",
    "protest_moratorium": "city_residents",
    "water_supply": "city_administration",
    "technology": "industrial_holding",
    "public_oversight": "city_administration",
    "pdk_plan": "environmental_ngo",
}

ROLE_SHORT_LABELS = {
    "city_administration": "Администрация",
    "industrial_holding": "Промкомплекс",
    "regional_government": "Регион",
    "city_residents": "Жители",
    "environmental_ngo": "Эко-НКО",
}


@lru_cache(maxsize=1)
def load_economy_config() -> dict[str, Any]:
    """Загружает конфигурацию экономики из config.json."""
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def default_preset_id() -> str:
    """Возвращает идентификатор базового пресета экономики."""
    return str(load_economy_config()["default_preset"])


def list_presets() -> dict[str, dict[str, Any]]:
    """Возвращает все доступные экономические пресеты."""
    return dict(load_economy_config()["presets"])


def get_preset(preset_id: str | None = None) -> dict[str, Any]:
    """Возвращает настройки указанного пресета (или базового по умолчанию)."""
    config = load_economy_config()
    key = preset_id or config["default_preset"]
    if key not in config["presets"]:
        raise KeyError(f"Неизвестный пресет экономики: {key!r}")
    return config["presets"][key]


def project_cost_millions(preset_id: str | None = None) -> int:
    """Смета проекта реконструкции в млн ₽."""
    return int(get_preset(preset_id)["project_cost_millions"])


def project_cost_rub(preset_id: str | None = None) -> float:
    """Смета проекта реконструкции в рублях."""
    return float(project_cost_millions(preset_id) * MILLION)


def all_budgets_millions(preset_id: str | None = None) -> dict[str, int]:
    """Стартовые бюджеты всех ролей в млн ₽ для пресета."""
    return {role_id: int(value) for role_id, value in get_preset(preset_id)["budgets_millions"].items()}


def role_budget_millions(role_id: str, preset_id: str | None = None) -> int:
    """Стартовый бюджет конкретной роли в млн ₽."""
    budgets = get_preset(preset_id)["budgets_millions"]
    if role_id not in budgets:
        raise KeyError(f"Неизвестная роль в конфиге экономики: {role_id!r}")
    return int(budgets[role_id])


def role_targets(role_id: str, preset_id: str | None = None) -> dict[str, Any]:
    """Рекомендуемые переговорные ориентиры роли для промптов и контекста."""
    return dict(get_preset(preset_id).get("targets_millions", {}).get(role_id, {}))
