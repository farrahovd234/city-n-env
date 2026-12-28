"""Дерево исходов (Слой 2): карточки судьбы 5 ролей по промежуточным метрикам v6.

Ветки выбираются строго сверху вниз (1 → N) по промежуточным показателям
(вина, ввод в срок, здоровье, миграция, капитализация, ESG, ОВОС, ПДК,
повторная авария, контроль и политстатусы) — без порогов по денежному KPI.
Тексты пояснений собираются только из фактически сработавших причин.
"""

from __future__ import annotations

from typing import Any

from .catalog import (
    ADMIN,
    GOVERNOR_LEADER,
    GOVERNOR_NEUTRAL,
    GOVERNOR_RED_ZONE,
    GUILT_ON_CITY,
    GUILT_ON_HOLDING,
    HOLDING,
    MAYOR_CRITICIZED,
    MAYOR_REELECTED,
    MAYOR_RESIGNATION,
    NGO,
    PUBLIC_OVERSIGHT,
    REGION,
    RESIDENTS,
    SENSORS,
    TARIFFS,
    TECHNOLOGY,
    WATER,
)
from .config import fates_config

TONE_LABELS = {
    "danger": "Критический исход",
    "warning": "Тревожный исход",
    "success": "Успех",
    "neutral": "Компромисс",
}


def _fmt_signed_int(value: int) -> str:
    sign = "+" if value > 0 else ("−" if value < 0 else "")
    return f"{sign}{abs(value):,}".replace(",", " ")


def _fmt_signed_pct(value: float) -> str:
    sign = "+" if value > 0 else ("−" if value < 0 else "")
    return f"{sign}{abs(value):.1f}%".replace(".", ",")


def _join_causes(causes: list[str], *, capitalize: bool = True) -> str:
    items = [item for item in causes if item]
    if not items:
        return ""
    if len(items) == 1:
        text = items[0]
    elif len(items) == 2:
        text = f"{items[0]} и {items[1]}"
    else:
        text = ", ".join(items[:-1]) + f" и {items[-1]}"
    return text[0].upper() + text[1:] if capitalize else text


def _trim_tags(tags: list[str], limit: int = 3) -> list[str]:
    unique: list[str] = []
    for tag in tags:
        if tag and tag not in unique:
            unique.append(tag)
        if len(unique) >= limit:
            break
    return unique


def _card(
    *,
    fate_id: str,
    tone: str,
    title: str,
    summary: str,
    tags: list[str],
    kpi: dict[str, Any],
    status_label: str | None = None,
) -> dict[str, Any]:
    return {
        "id": fate_id,
        "tone": tone,
        "tone_label": TONE_LABELS[tone],
        "title": title,
        "summary": summary,
        "tags": _trim_tags(tags),
        "status_label": status_label,
        "kpi_mln": kpi["total_mln"],
        "lost_health": kpi["lost_health"],
        "deaths": kpi["deaths"],
    }


def _holding_fate(
    *,
    cfg: dict[str, float],
    guilt: str | None,
    commissioning_month: int | None,
    has_ndt: bool,
    has_sensors: bool,
    has_oversight: bool,
    ovos_level: str,
    pdk_breached: bool,
    acc_occurred: bool,
    esg_delta: float,
    lost_health: int,
    kpi: dict[str, Any],
) -> dict[str, Any]:
    health_critical = int(cfg["health_critical"])
    esg_toxic = float(cfg["esg_toxic"])
    esg_leader = float(cfg["esg_leader"])

    tags: list[str] = []
    if commissioning_month is None:
        tags.append("Недострой")
    if guilt == GUILT_ON_HOLDING:
        tags.append("Вина холдинга")
    if acc_occurred:
        tags.append("Повторная авария")
    if pdk_breached:
        tags.append("Срыв ПДК")
    if has_ndt:
        tags.append("НДТ")
    tags.append(f"ESG {_fmt_signed_int(round(esg_delta))}")

    if guilt == GUILT_ON_HOLDING and (
        commissioning_month is None
        or lost_health > health_critical
        or acc_occurred
        or ovos_level == "critical"
    ):
        causes = []
        if commissioning_month is None:
            causes.append("недострой")
        if lost_health > health_critical:
            causes.append("тяжёлый ущерб здоровью")
        if acc_occurred:
            causes.append("повторная авария")
        if ovos_level == "critical":
            causes.append("критический ОВОС")
        reason = _join_causes(causes, capitalize=False)
        return _card(
            fate_id="holding_criminal",
            tone="danger",
            title="Срок директору",
            summary=f"Признание вины и {reason} довели до уголовного дела.",
            tags=tags,
            kpi=kpi,
        )
    if (
        commissioning_month is None
        or esg_delta <= esg_toxic
        or ovos_level == "critical"
        or lost_health > health_critical
    ):
        causes = []
        if commissioning_month is None:
            causes.append("недострой")
        if esg_delta <= esg_toxic:
            causes.append("обвал ESG")
        if ovos_level == "critical":
            causes.append("критический ОВОС")
        if lost_health > health_critical:
            causes.append("тяжёлый ущерб здоровью")
        return _card(
            fate_id="holding_toxic",
            tone="danger",
            title="Токсичный актив",
            summary=f"{_join_causes(causes)}: суды и дисконт к активу.",
            tags=tags,
            kpi=kpi,
        )
    if acc_occurred or pdk_breached or (not has_sensors and not has_oversight):
        causes = []
        if acc_occurred:
            causes.append("повторная авария")
        if pdk_breached:
            causes.append("срыв ПДК")
        if not has_sensors and not has_oversight:
            causes.append("закрытые данные")
        return _card(
            fate_id="holding_reputation_hit",
            tone="warning",
            title="Удар по репутации",
            summary=f"{_join_causes(causes)}: проверки и штрафы.",
            tags=tags,
            kpi=kpi,
        )
    if (
        commissioning_month is not None
        and has_ndt
        and esg_delta >= esg_leader
        and ovos_level == "low"
        and not acc_occurred
        and not pdk_breached
    ):
        return _card(
            fate_id="holding_green_leader",
            tone="success",
            title="Зелёный лидер",
            summary="НДТ и чистый ОВОС открыли доступ к зелёным деньгам.",
            tags=tags,
            kpi=kpi,
        )
    summary = (
        "Работает на базовом ремонте без крупных санкций."
        if not has_ndt
        else "Работает стабильно, но контроль остался неполным."
    )
    return _card(
        fate_id="holding_balanced",
        tone="neutral",
        title="Осторожный баланс",
        summary=summary,
        tags=tags,
        kpi=kpi,
    )


def _admin_fate(
    *,
    cfg: dict[str, float],
    mayor_status: str,
    guilt: str | None,
    commissioning_month: int | None,
    has_water: bool,
    ovos_level: str,
    lost_health: int,
    net_migration: int,
    capital_pct: float,
    kpi: dict[str, Any],
) -> dict[str, Any]:
    health_critical = int(cfg["health_critical"])
    health_low = int(cfg["health_low"])
    migration_warning = int(cfg["migration_warning"])
    capital_warning = float(cfg["capital_warning_pct"])

    tags: list[str] = []
    if commissioning_month is None:
        tags.append("Недострой")
    if guilt == GUILT_ON_CITY:
        tags.append("Вина города")
    if net_migration:
        tags.append(f"Миграция {_fmt_signed_int(net_migration)}")
    if capital_pct:
        tags.append(f"Капитал {_fmt_signed_pct(capital_pct)}")

    if mayor_status == MAYOR_RESIGNATION:
        if guilt == GUILT_ON_CITY and lost_health > health_critical:
            return _card(
                fate_id="admin_criminal",
                tone="danger",
                title="Дело о халатности",
                summary="Признанная вина города при тяжком ущербе здоровью.",
                tags=tags,
                kpi=kpi,
                status_label=mayor_status,
            )
        causes = []
        if commissioning_month is None:
            causes.append("недострой")
        if not has_water:
            causes.append("нет подвоза воды")
        if guilt == GUILT_ON_CITY and ovos_level == "critical":
            causes.append("вина города и провал ОВОС")
        if net_migration <= int(cfg["migration_severe"]):
            causes.append("массовый отток")
        summary = (
            f"{_join_causes(causes)} — отставка мэра и проверка."
            if causes
            else "Отставка мэра и проверка СК."
        )
        return _card(
            fate_id="admin_resignation",
            tone="danger",
            title=MAYOR_RESIGNATION,
            summary=summary,
            tags=tags,
            kpi=kpi,
            status_label=mayor_status,
        )
    if mayor_status == MAYOR_CRITICIZED and (
        net_migration <= migration_warning or capital_pct <= capital_warning
    ):
        causes = []
        if net_migration <= migration_warning:
            causes.append("отток жителей")
        if capital_pct <= capital_warning:
            causes.append("падение стоимости жилья")
        return _card(
            fate_id="admin_recession",
            tone="warning",
            title="Кризис занятости",
            summary=f"{_join_causes(causes)}: мэрия под критикой.",
            tags=tags,
            kpi=kpi,
            status_label=mayor_status,
        )
    if mayor_status == MAYOR_REELECTED and capital_pct >= 0 and lost_health <= health_low:
        return _card(
            fate_id="admin_mandate",
            tone="success",
            title="Уверенный мандат",
            summary="Здоровье сохранено, город вырос в цене.",
            tags=tags,
            kpi=kpi,
            status_label=mayor_status,
        )
    summary = (
        "Мэр переизбран, но запас прочности невелик."
        if mayor_status == MAYOR_REELECTED
        else "Пост удержан, но критика не стихла."
    )
    return _card(
        fate_id="admin_fragile",
        tone="neutral",
        title="Хрупкий баланс",
        summary=summary,
        tags=tags,
        kpi=kpi,
        status_label=mayor_status,
    )


def _region_fate(
    *,
    cfg: dict[str, float],
    governor_status: str,
    guilt: str | None,
    commissioning_month: int | None,
    delayed: bool,
    has_sensors: bool,
    has_oversight: bool,
    ovos_level: str,
    pdk_breached: bool,
    acc_occurred: bool,
    lost_health: int,
    net_migration: int,
    kpi: dict[str, Any],
) -> dict[str, Any]:
    health_critical = int(cfg["health_critical"])
    migration_warning = int(cfg["migration_warning"])

    tags: list[str] = []
    if commissioning_month is None:
        tags.append("Недострой")
    elif delayed:
        tags.append("Срыв срока")
    if pdk_breached:
        tags.append("Срыв ПДК")
    if acc_occurred:
        tags.append("Повторная авария")
    if net_migration <= migration_warning:
        tags.append(f"Миграция {_fmt_signed_int(net_migration)}")

    if (
        commissioning_month is None
        or (ovos_level == "critical" and lost_health > health_critical)
        or (pdk_breached and lost_health > health_critical)
        or (acc_occurred and not has_sensors and not has_oversight and guilt != GUILT_ON_HOLDING)
    ):
        causes = []
        if commissioning_month is None:
            causes.append("недострой")
        if ovos_level == "critical" and lost_health > health_critical:
            causes.append("провал ОВОС и массовый ущерб")
        if pdk_breached and lost_health > health_critical:
            causes.append("срыв ПДК при массовом ущербе" if commissioning_month is None else "срыв ПДК и массовый ущерб")
        if acc_occurred and not has_sensors and not has_oversight and guilt != GUILT_ON_HOLDING:
            causes.append("повторная авария без контроля")
        return _card(
            fate_id="region_criminal",
            tone="danger",
            title="Посадки в правительстве",
            summary=f"{_join_causes(causes)}: дело о халатности.",
            tags=tags,
            kpi=kpi,
            status_label=governor_status,
        )
    if governor_status == GOVERNOR_RED_ZONE:
        causes = []
        if ovos_level == "critical":
            causes.append("критический ОВОС")
        if pdk_breached:
            causes.append("срыв ПДК")
        if lost_health > health_critical:
            causes.append("высокий ущерб здоровью")
        reason = _join_causes(causes) if causes else "Провал надзора"
        return _card(
            fate_id="region_red_zone",
            tone="danger",
            title="Красная зона центра",
            summary=f"{reason} — регион под жёстким контролем.",
            tags=tags,
            kpi=kpi,
            status_label=governor_status,
        )
    if governor_status == GOVERNOR_LEADER:
        return _card(
            fate_id="region_leader",
            tone="success",
            title="Лидер нацпроекта",
            summary="В срок, с НДТ и без нарушений ОВОС.",
            tags=tags,
            kpi=kpi,
            status_label=governor_status,
        )
    if governor_status == GOVERNOR_NEUTRAL and (
        acc_occurred or delayed or net_migration <= migration_warning
    ):
        causes = []
        if delayed:
            causes.append("срыв срока")
        if acc_occurred:
            causes.append("повторная авария")
        if net_migration <= migration_warning:
            causes.append("отток жителей")
        return _card(
            fate_id="region_pressure",
            tone="warning",
            title="Потеря темпа",
            summary=f"{_join_causes(causes)}: надзор сверху усилился.",
            tags=tags,
            kpi=kpi,
            status_label=governor_status,
        )
    return _card(
        fate_id="region_stable",
        tone="neutral",
        title="Тихая стабилизация",
        summary="Без скандалов, но и без яркого результата.",
        tags=tags,
        kpi=kpi,
        status_label=governor_status,
    )


def _residents_fate(
    *,
    cfg: dict[str, float],
    commissioning_month: int | None,
    has_water: bool,
    has_tariffs: bool,
    has_ndt: bool,
    acc_occurred: bool,
    lost_health: int,
    net_migration: int,
    capital_pct: float,
    kpi: dict[str, Any],
) -> dict[str, Any]:
    health_critical = int(cfg["health_critical"])
    health_low = int(cfg["health_low"])
    migration_severe = int(cfg["migration_severe"])
    migration_res_warning = int(cfg["migration_residents_warning"])

    tags: list[str] = []
    if commissioning_month is None:
        tags.append("Недострой")
    if not has_water:
        tags.append("Без воды")
    if not has_tariffs:
        tags.append("Рост тарифов")
    if acc_occurred:
        tags.append("Повторная авария")
    if net_migration:
        tags.append(f"Миграция {_fmt_signed_int(net_migration)}")
    if capital_pct:
        tags.append(f"Жильё {_fmt_signed_pct(capital_pct)}")

    if (
        commissioning_month is None
        or not has_water
        or lost_health > health_critical
        or net_migration <= migration_severe
    ):
        causes = []
        if commissioning_month is None:
            causes.append("недострой")
        if not has_water:
            causes.append("нет чистой воды")
        if lost_health > health_critical:
            causes.append("тяжёлые болезни")
        if net_migration <= migration_severe:
            causes.append("обвал населения")
        return _card(
            fate_id="residents_exodus",
            tone="danger",
            title="Отток из города",
            summary=f"{_join_causes(causes)}: семьи начали уезжать.",
            tags=tags,
            kpi=kpi,
        )
    if (
        not has_tariffs
        or acc_occurred
        or net_migration <= migration_res_warning
        or capital_pct < 0
    ):
        causes = []
        if not has_tariffs:
            causes.append("рост тарифов")
        if acc_occurred:
            causes.append("повторная авария")
        if net_migration <= migration_res_warning:
            causes.append("отток семей")
        if capital_pct < 0:
            causes.append("падение стоимости жилья")
        return _card(
            fate_id="residents_high_price",
            tone="warning",
            title="Высокая цена",
            summary=f"{_join_causes(causes)}: удар по уровню жизни.",
            tags=tags,
            kpi=kpi,
        )
    if (
        commissioning_month is not None
        and has_water
        and has_tariffs
        and has_ndt
        and net_migration >= 0
        and capital_pct >= 0
        and lost_health <= health_low
    ):
        return _card(
            fate_id="residents_livable",
            tone="success",
            title="Город для жизни",
            summary="Чистая вода, защита тарифов и рост жилья.",
            tags=tags,
            kpi=kpi,
        )
    return _card(
        fate_id="residents_mixed",
        tone="neutral",
        title="С оговорками",
        summary="Вода есть, но базовый ремонт оставляет тревогу.",
        tags=tags,
        kpi=kpi,
    )


def _ngo_fate(
    *,
    cfg: dict[str, float],
    commissioning_month: int | None,
    has_ndt: bool,
    has_sensors: bool,
    has_oversight: bool,
    pdk_breached: bool,
    acc_occurred: bool,
    risk_pct: int | None,
    lost_health: int,
    kpi: dict[str, Any],
) -> dict[str, Any]:
    health_critical = int(cfg["health_critical"])

    tags: list[str] = []
    if commissioning_month is None:
        tags.append("Недострой")
    if not has_sensors:
        tags.append("Нет датчиков")
    if not has_oversight:
        tags.append("Нет приёмки ОВОС")
    if pdk_breached:
        tags.append("Срыв ПДК")
    if acc_occurred:
        tags.append("Повторная авария")
    if has_ndt:
        tags.append("НДТ")
    if risk_pct is not None:
        tags.append(f"Риск аварии {risk_pct}%")

    if (
        commissioning_month is None
        or (not has_sensors and not has_oversight)
        or lost_health > health_critical
    ):
        causes = []
        if commissioning_month is None:
            causes.append("недострой")
        if not has_sensors and not has_oversight:
            causes.append("нет контроля")
        if lost_health > health_critical:
            causes.append("массовый ущерб здоровью")
        return _card(
            fate_id="ngo_shut_out",
            tone="danger",
            title="Выключены из игры",
            summary=f"{_join_causes(causes)} — река осталась без защиты.",
            tags=tags,
            kpi=kpi,
        )
    if pdk_breached or acc_occurred or not has_sensors or not has_oversight:
        causes = []
        if pdk_breached:
            causes.append("срыв ПДК")
        if acc_occurred:
            causes.append("повторная авария")
        if not has_sensors:
            causes.append("нет датчиков")
        if not has_oversight:
            causes.append("нет приёмки ОВОС")
        return _card(
            fate_id="ngo_paper_victory",
            tone="warning",
            title="Победа на бумаге",
            summary=f"{_join_causes(causes)}: итог контроля ослаблен.",
            tags=tags,
            kpi=kpi,
        )
    if (
        commissioning_month is not None
        and has_ndt
        and has_sensors
        and has_oversight
        and not pdk_breached
        and not acc_occurred
    ):
        return _card(
            fate_id="ngo_systemic_win",
            tone="success",
            title="Системная победа",
            summary="НДТ, датчики и приёмка снизили риск до минимума.",
            tags=tags,
            kpi=kpi,
        )
    return _card(
        fate_id="ngo_compromise",
        tone="neutral",
        title="Компромисс с риском",
        summary="Контроль работает, но очистка лишь базовая.",
        tags=tags,
        kpi=kpi,
    )


def build_role_fates(
    *,
    acting: set[str],
    guilt: str | None,
    commissioning_month: int | None,
    promised_months: int,
    ovos_challenge: dict[str, Any],
    pdk_breach: dict[str, Any],
    repeat_accident: dict[str, Any],
    health: dict[str, Any],
    migration: dict[str, Any],
    esg: dict[str, Any],
    political: dict[str, str],
    kpis: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Строит карточки судьбы для всех 5 ролей по промежуточным показателям v6."""
    cfg = fates_config()
    has_ndt = TECHNOLOGY in acting
    has_sensors = SENSORS in acting
    has_oversight = PUBLIC_OVERSIGHT in acting
    has_water = WATER in acting
    has_tariffs = TARIFFS in acting
    delayed = commissioning_month is not None and commissioning_month > promised_months

    ovos_level = str(ovos_challenge["level"])
    pdk_breached = bool(pdk_breach["breached"])
    acc_occurred = bool(repeat_accident["occurred"])
    risk_pct = repeat_accident["risk_pct"]
    lost_health = int(health["lost_health"])
    net_migration = int(migration["net_migration"])
    capital_pct = float(migration["city_capital_pct"])
    esg_delta = float(esg["esg_delta_mln"])
    mayor_status = political["mayor_status"]
    governor_status = political["governor_status"]

    return {
        HOLDING: _holding_fate(
            cfg=cfg,
            guilt=guilt,
            commissioning_month=commissioning_month,
            has_ndt=has_ndt,
            has_sensors=has_sensors,
            has_oversight=has_oversight,
            ovos_level=ovos_level,
            pdk_breached=pdk_breached,
            acc_occurred=acc_occurred,
            esg_delta=esg_delta,
            lost_health=lost_health,
            kpi=kpis[HOLDING],
        ),
        ADMIN: _admin_fate(
            cfg=cfg,
            mayor_status=mayor_status,
            guilt=guilt,
            commissioning_month=commissioning_month,
            has_water=has_water,
            ovos_level=ovos_level,
            lost_health=lost_health,
            net_migration=net_migration,
            capital_pct=capital_pct,
            kpi=kpis[ADMIN],
        ),
        REGION: _region_fate(
            cfg=cfg,
            governor_status=governor_status,
            guilt=guilt,
            commissioning_month=commissioning_month,
            delayed=delayed,
            has_sensors=has_sensors,
            has_oversight=has_oversight,
            ovos_level=ovos_level,
            pdk_breached=pdk_breached,
            acc_occurred=acc_occurred,
            lost_health=lost_health,
            net_migration=net_migration,
            kpi=kpis[REGION],
        ),
        RESIDENTS: _residents_fate(
            cfg=cfg,
            commissioning_month=commissioning_month,
            has_water=has_water,
            has_tariffs=has_tariffs,
            has_ndt=has_ndt,
            acc_occurred=acc_occurred,
            lost_health=lost_health,
            net_migration=net_migration,
            capital_pct=capital_pct,
            kpi=kpis[RESIDENTS],
        ),
        NGO: _ngo_fate(
            cfg=cfg,
            commissioning_month=commissioning_month,
            has_ndt=has_ndt,
            has_sensors=has_sensors,
            has_oversight=has_oversight,
            pdk_breached=pdk_breached,
            acc_occurred=acc_occurred,
            risk_pct=risk_pct,
            lost_health=lost_health,
            kpi=kpis[NGO],
        ),
    }
