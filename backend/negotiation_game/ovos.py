"""Процедурная проверка ОВОС и качественный санитарный статус перед голосованием.

Не раскрывает точных цифр смертности и миграции и не разыгрывает случайные события:
повторная авария показывается только как процент риска из `consequences_model.metrics`.
"""

from __future__ import annotations

from typing import Any

from consequences_model.catalog import PDK_PLAN, PLANT_MODE, PUBLIC_OVERSIGHT, SENSORS, TECHNOLOGY, WATER
from consequences_model.config import merge_model_config, ovos_config
from consequences_model.metrics import evaluate_repeat_accident

from .rules import project_funding

RISK_LABELS = {
    "low": "Низкий",
    "elevated": "Повышенный",
    "critical": "Критический",
}


def assess_procedural_ovos(state: dict[str, Any], total_cost: float) -> dict[str, Any]:
    """Проверяет все 11 рычагов на процедурные риски ОВОС, ПДК, здоровья и повторной аварии."""
    levers = state.get("levers") or {}
    open_sensors = bool(levers.get("open_sensors"))
    public_oversight = bool(levers.get("public_oversight"))
    pdk_plan = bool(levers.get("pdk_plan"))
    technology = str(levers.get("technology") or "basic")
    water_supply = bool(levers.get("water_supply"))
    tariffs_freeze = bool(levers.get("tariffs_freeze"))
    tax_relief = bool(levers.get("tax_relief"))
    protest_moratorium = bool(levers.get("protest_moratorium"))
    plant_mode = str(levers.get("plant_mode") or "100%")
    guilt = str(levers.get("guilt") or "shared")
    timeline = int(levers.get("timeline") or 36)

    collected, deficit = project_funding(state, total_cost)
    coverage = (collected / total_cost) if total_cost > 0 else 1.0
    consequences_overrides = state.get("consequences_overrides")
    model_cfg = merge_model_config(consequences_overrides) if consequences_overrides else None
    ovos_cfg = model_cfg["ovos"] if model_cfg is not None else ovos_config()
    execution_cfg = model_cfg["execution"] if model_cfg is not None else merge_model_config({})["execution"]
    pdk_min_coverage = float(ovos_cfg["pdk_breach"]["min_coverage"])
    build_min_coverage = float(execution_cfg["min_coverage_to_build"])

    # Активные меры для оценки вероятности повторной аварии (без броска RNG).
    active_levers: set[str] = set()
    if open_sensors:
        active_levers.add(SENSORS)
    if public_oversight:
        active_levers.add(PUBLIC_OVERSIGHT)
    if pdk_plan:
        active_levers.add(PDK_PLAN)
    if technology == "ndt":
        active_levers.add(TECHNOLOGY)
    if water_supply:
        active_levers.add(WATER)
    if plant_mode == "70%":
        active_levers.add(PLANT_MODE)

    accident = evaluate_repeat_accident(
        acting=active_levers,
        commissioning_month=timeline,
        seed=0,
        roll_events=False,
        config=model_cfg,
    )

    criteria = [
        {
            "id": "open_sensors",
            "label": "Открытые эко-датчики 24/7",
            "passed": open_sensors,
            "detail": (
                "независимый онлайн-мониторинг включён"
                if open_sensors
                else "нет независимого онлайн-мониторинга (риск жалоб в Росприроднадзор и скрытых сбросов)"
            ),
        },
        {
            "id": "public_oversight",
            "label": "Общественный экоконтроль (приёмка ОВОС)",
            "passed": public_oversight,
            "detail": (
                "НКО и жители участвуют в приёмке этапов и получают сырые замеры"
                if public_oversight
                else "нет допуска общества к приёмке работ и сырым протоколам"
            ),
        },
        {
            "id": "timeline_ok",
            "label": "Срок реконструкции ≤ 36 мес.",
            "passed": timeline <= 36,
            "detail": (
                f"зафиксирован срок {timeline} мес."
                if timeline <= 36
                else f"срок затянут до {timeline} мес. (повышенный риск претензий надзора)"
            ),
        },
        {
            "id": "pdk_plan",
            "label": "План поэтапного снижения выбросов (ПДК)",
            "passed": pdk_plan,
            "detail": (
                "зафиксированы контрольные точки на 6 и 12 мес."
                if pdk_plan
                else "промежуточные контрольные точки ПДК на период стройки не закреплены"
            ),
        },
        {
            "id": "technology_ndt",
            "label": "Технология очистки НДТ",
            "passed": technology == "ndt",
            "detail": (
                "выбраны наилучшие доступные технологии (НДТ)"
                if technology == "ndt"
                else "базовый ремонт (остаётся фоновый риск и вероятность повторной аварии)"
            ),
        },
    ]

    warnings: list[str] = []
    if coverage < build_min_coverage:
        warnings.append(
            f"Критический дефицит сметы ({coverage:.0%} < {build_min_coverage:.0%}): "
            "даже при принятии протокола стройка НЕ начнётся (гарантированный недострой)."
        )
    if not open_sensors and not public_oversight:
        warnings.append(
            "Критический риск оспаривания ОВОС: отсутствуют и открытые датчики 24/7, и общественный контроль приёмки "
            "(вероятны жалобы в Росприроднадзор, задержка ввода и штраф холдингу)."
        )
    else:
        if not open_sensors:
            warnings.append(
                "Нет открытых эко-датчиков 24/7: данные о сбросах непрозрачны для жителей и надзора, выше риск повторной аварии."
            )
        if not public_oversight:
            warnings.append(
                "Не закреплён общественный экоконтроль (приёмка ОВОС): сохраняется риск судебного оспаривания заключения."
            )

    if timeline > 36:
        if timeline >= 48 and technology != "ndt":
            warnings.append(
                f"Срок реконструкции {timeline} мес. при базовом ремонте резко повышает риск оспаривания ОВОС и предписаний надзора."
            )
        else:
            warnings.append(
                f"Срок реконструкции {timeline} мес. превышает базовый ориентир 36 мес. — возможны предписания о затягивании мер."
            )

    # Точная причина риска срыва ПДК (без ложного обвинения в 100% при НДТ или недофинансировании).
    pdk_reasons: list[str] = []
    if pdk_plan:
        if coverage < pdk_min_coverage:
            pdk_reasons.append(f"недофинансирования сметы ({coverage:.0%} < {pdk_min_coverage:.0%})")
        if plant_mode == "100%" and technology != "ndt":
            pdk_reasons.append("работы комбината на 100% мощности при базовом ремонте (без НДТ)")
    pdk_breach_risk = bool(pdk_reasons)
    if pdk_breach_risk:
        annulled_names: list[str] = []
        if protest_moratorium:
            annulled_names.append("мораторий на протесты")
        if tax_relief:
            annulled_names.append("налоговые льготы холдинга")
        annul_note = (
            f" При срыве будут аннулированы: {', '.join(annulled_names)}."
            if annulled_names
            else " При срыве холдингу грозит штраф и отзыв льгот/моратория."
        )
        warnings.append(
            f"Риск срыва контрольных точек ПДК (6 и 12 мес.) из-за {' и '.join(pdk_reasons)}.{annul_note}"
        )

    if not water_supply:
        warnings.append(
            "Санитарный риск: не гарантирован подвоз чистой питьевой воды на период реконструкции."
        )
    elif technology != "ndt":
        warnings.append(
            "Технологический риск: базовый ремонт оставляет фоновое загрязнение после ввода очистных."
        )

    if not tariffs_freeze:
        warnings.append(
            "Социальный риск: тарифы ЖКХ не заморожены — возможно недовольство жителей и удар по благополучию семей."
        )
    if plant_mode == "70%" and timeline >= 48:
        warnings.append(
            "Экономический риск: длительный режим 70% (48 мес.) усиливает отток кадров и давление на бюджет города."
        )

    if (
        (not open_sensors and not public_oversight)
        or (not open_sensors and timeline > 36)
        or (timeline >= 48 and technology != "ndt")
    ):
        ovos_risk = "critical"
    elif open_sensors and public_oversight and timeline <= 36 and ((pdk_plan and not pdk_breach_risk) or technology == "ndt"):
        ovos_risk = "low"
    else:
        ovos_risk = "elevated"

    if guilt == "city" and ovos_risk == "critical":
        warnings.append(
            "Политический риск для мэрии: признание вины за городом при критическом риске ОВОС грозит проверкой и отставкой руководства."
        )
    if not open_sensors or not public_oversight:
        warnings.append(
            "Если жители и Эко-НКО не поддержат протокол на голосовании, риск судебного оспаривания ОВОС возрастёт."
        )

    if not water_supply or (timeline > 42 and plant_mode != "70%" and (not pdk_plan or pdk_breach_risk)):
        health_risk = "critical"
    elif (
        water_supply
        and technology == "ndt"
        and open_sensors
        and timeline <= 36
        and (plant_mode == "70%" or (pdk_plan and not pdk_breach_risk))
    ):
        health_risk = "low"
    else:
        health_risk = "elevated"

    return {
        "ovos_risk": ovos_risk,
        "ovos_risk_label": RISK_LABELS[ovos_risk],
        "health_risk": health_risk,
        "health_risk_label": RISK_LABELS[health_risk],
        "repeat_accident_risk_pct": accident["risk_pct"],
        "repeat_accident_label": accident["label"],
        "pdk_breach_risk": pdk_breach_risk,
        "criteria": criteria,
        "warnings": warnings,
        "deficit_rub": deficit,
    }


def render_procedural_ovos(state: dict[str, Any], total_cost: float) -> str:
    """Форматирует компактную сводку процедурной проверки ОВОС для промпта перед голосованием."""
    status = assess_procedural_ovos(state, total_cost)
    lines = [
        "ПРОЦЕДУРНАЯ ПРОВЕРКА ОВОС И САНИТАРНЫЙ СТАТУС (без финальных расчётных цифр смертности/миграции):",
        f"- Риск оспаривания ОВОС и надзорных претензий: {status['ovos_risk_label']}.",
        f"- Санитарный риск для здоровья жителей: {status['health_risk_label']}.",
        f"- Вероятность повторной аварии за 10 лет: {status['repeat_accident_risk_pct']}% ({status['repeat_accident_label']}).",
    ]
    for item in status["criteria"]:
        mark = "OK" if item["passed"] else "РИСК"
        lines.append(f"  [{mark}] {item['label']}: {item['detail']}.")
    if status["warnings"]:
        lines.append("Замечания процедуры общественных обсуждений:")
        for warning in status["warnings"]:
            lines.append(f"- {warning}")
    return "\n".join(lines)
