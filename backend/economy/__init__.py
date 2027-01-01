"""Единый источник правды для экономики игры: смета, пресеты бюджетов и динамические эффекты рычагов."""

from .budgets import (
    effective_budget_millions,
    lever_cost_millions,
    lever_cost_rub,
    lever_effect_summary,
    lever_effects_for_value,
    role_budget_breakdown,
    spent_on_role_levers_rub,
)
from .config import (
    CONFIG_PATH,
    LEVER_OWNERS,
    MILLION,
    ROLE_SHORT_LABELS,
    all_budgets_millions,
    default_preset_id,
    get_preset,
    list_presets,
    load_economy_config,
    project_cost_millions,
    project_cost_rub,
    role_budget_millions,
    role_targets,
)

__all__ = [
    "CONFIG_PATH",
    "LEVER_OWNERS",
    "MILLION",
    "ROLE_SHORT_LABELS",
    "all_budgets_millions",
    "default_preset_id",
    "effective_budget_millions",
    "get_preset",
    "lever_cost_millions",
    "lever_cost_rub",
    "lever_effect_summary",
    "lever_effects_for_value",
    "list_presets",
    "load_economy_config",
    "project_cost_millions",
    "project_cost_rub",
    "role_budget_breakdown",
    "role_budget_millions",
    "role_targets",
    "spent_on_role_levers_rub",
]
