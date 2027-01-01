"""Загрузка конфигурации модели последствий и доступ к весам и порогам."""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(__file__).with_name("config.json")


@lru_cache(maxsize=1)
def load_model_config() -> dict[str, Any]:
    """Загружает параметры модели последствий из config.json."""
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Рекурсивно объединяет словари, не изменяя исходные объекты."""
    merged = deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def merge_model_config(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Возвращает копию config.json с наложенными переопределениями сценария (кэш не мутируется)."""
    base = load_model_config()
    if not overrides:
        return deepcopy(base)
    return _deep_merge(base, overrides)


def active_model_version() -> int:
    """Версия модели, подключённая к текущему игровому пайплайну."""
    return int(load_model_config()["active_model_version"])


def horizon_months() -> int:
    """Горизонт расчёта последствий в месяцах (10 лет = 120)."""
    return int(load_model_config()["horizon_months"])


def timeline_months() -> tuple[int, int]:
    """Допустимый диапазон срока реконструкции (мин., макс.) в месяцах."""
    low, high = load_model_config()["timeline_months"]
    return int(low), int(high)


def water_max_months() -> int:
    """Максимальный срок действия подвоза питьевой воды в месяцах."""
    return int(load_model_config()["water_max_months"])


def execution_config() -> dict[str, Any]:
    """Коэффициенты исполнения обязательств и задержек ввода."""
    return load_model_config()["execution"]


def health_config() -> dict[str, float]:
    """Параметры расчёта заболеваемости, смертности и ущерба здоровью (3.1)."""
    return load_model_config()["health"]


def migration_config() -> dict[str, float]:
    """Параметры расчёта миграции и капитализации города N (3.2)."""
    return load_model_config()["migration"]


def ovos_config() -> dict[str, Any]:
    """Параметры надзорного статуса ОВОС, повторной аварии и срыва ПДК (3.3)."""
    return load_model_config()["ovos"]


def esg_config() -> dict[str, float]:
    """Веса ESG-капитализации холдинга в млн ₽ (3.4.1)."""
    return load_model_config()["esg_mln"]


def political_config() -> dict[str, int]:
    """Пороги политического статуса мэра и губернатора (3.4.2)."""
    return load_model_config()["political"]


def fates_config() -> dict[str, float]:
    """Пороги промежуточных метрик для дерева исходов 5 ролей (4.2)."""
    return load_model_config()["fates"]


def kpi_config() -> dict[str, dict[str, float]]:
    """Параметры личных денежных KPI ролей в млн ₽ (4)."""
    return load_model_config()["kpi_mln"]
