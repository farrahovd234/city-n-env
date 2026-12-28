"""Текстовое представление игры: отчёт, протокол, история и сводки для промптов.

Функции читают переданные данные и возвращают строки; не вызывают модели и не
изменяют состояние.
"""

from consequences_model.config import execution_config, merge_model_config
from economy import lever_effect_summary

from .rules import contribution_limit, is_owner, project_funding


def format_money(amount) -> str:
    if amount is None:
        return "—"
    try:
        val = float(amount)
    except (ValueError, TypeError):
        return str(amount)
    if abs(val) >= 1_000_000:
        millions = val / 1_000_000
        if millions.is_integer():
            return f"{int(millions)} млн руб."
        return f"{millions:.1f} млн руб."
    if abs(val) > 0:
        if not val.is_integer():
            return f"{val:,.2f} руб.".replace(",", " ").replace(".", ",", 1)
        return f"{int(val):,} руб.".replace(",", " ")
    return "0 руб."


def _short_money(amount: float) -> str:
    text = format_money(amount)
    return text.removesuffix(" руб.") if text.endswith(" млн руб.") else text


def _funding_math_lines(state: dict, total_cost: float) -> list[str]:
    total_c, deficit = project_funding(state, total_cost)
    coverage_pct = round(total_c / total_cost * 100) if total_cost else 100
    terms = [
        _short_money(val)
        for p_data in state["players"].values()
        if (val := (p_data.get("contribution") or 0.0)) > 0
    ]
    formula = " + ".join(terms) if terms else "0 руб."
    has_lever_spend = any((p_data.get("spent_on_levers") or 0.0) > 0 for p_data in state["players"].values())
    lines = [
        f"Итого в смете очистных (сумма взносов): {formula} = {format_money(total_c)} из {format_money(total_cost)} ({coverage_pct}%).",
    ]
    if deficit > 0:
        extra = " (доп. расходы на условия, например подвоз воды, сюда не входят)" if has_lever_spend else ""
        lines.append(
            f"Не хватает до полной сметы: {format_money(total_cost)} - {format_money(total_c)} = {format_money(deficit)}{extra}."
        )
    else:
        lines.append("Дефицит сметы: 0 руб. (бюджет полностью закрыт).")
    return lines


def _signed_money(amount: float) -> str:
    if amount > 0:
        return f"+{format_money(amount)}"
    if amount < 0:
        return f"−{format_money(abs(amount))}"
    return "0 руб."


def _format_modifiers(modifiers: list[dict], levers_config: list[dict] | None = None) -> str:
    if not modifiers:
        return ""
    titles = {lev["id"]: lev["title"] for lev in (levers_config or ())}
    parts = [f"{titles.get(m['lever_id'], m['lever_id'])}: {_signed_money(m['delta_rub'])}" for m in modifiers]
    return "; ".join(parts)


def render_profile(profile, state, speaker):
    attrs = profile.get("attrs", {})
    base_budget = profile.get("money", 0)
    p_state = state.get("players", {}).get(speaker, {})
    current_contrib = p_state.get("contribution") or 0.0
    spent_on_levers = p_state.get("spent_on_levers", 0.0)
    budget_delta = p_state.get("budget_delta", -spent_on_levers)
    effective_budget = p_state.get("effective_budget")
    if effective_budget is None:
        effective_budget = max(0.0, base_budget + budget_delta)
    modifiers = p_state.get("budget_modifiers") or []
    mod_note = f" ({_format_modifiers(modifiers)})" if modifiers else ""
    limit = contribution_limit(p_state)
    if limit is not None:
        lines = [
            f"Стартовый резерв стороны: {format_money(base_budget)}",
            f"Влияние активных условий на бюджет: {_signed_money(budget_delta)}{mod_note}",
            f"Доступный бюджет с учётом условий: {format_money(effective_budget)}",
            f"Текущий зафиксированный взнос стороны в протоколе: {format_money(current_contrib)}",
            f"Доступно на взнос с учётом анкеты: {format_money(limit)}",
        ]
        if current_contrib > 0:
            lines.append(f"Ещё можно добавить к текущему взносу: {format_money(max(0.0, limit - current_contrib))}")
        if budget_delta < 0 and limit < base_budget:
            lines.append(
                f"Важно: {format_money(abs(budget_delta))} занято на условия протокола, "
                f"поэтому в фонд очистных вы можете внести не более {format_money(limit)} (не обещайте {format_money(base_budget)}!)."
            )
        elif budget_delta > 0:
            lines.append(
                f"Важно: за счёт условий протокола ваш доступный резерв увеличен до {format_money(effective_budget)} "
                f"(текущий потолок взноса: {format_money(limit)})."
            )
        return "\n".join(lines)

    lines = [
        f"Стартовый резерв стороны: {format_money(base_budget)}",
        f"Влияние активных условий на бюджет: {_signed_money(budget_delta)}{mod_note}",
        f"Текущий зафиксированный взнос стороны в протоколе: {format_money(current_contrib)}",
        f"Доступно на взнос в очистные сооружения: {format_money(effective_budget)}",
        f"Минимально приемлемая доля в проекте: {attrs.get('min_share', 0):g}%",
        f"Комфортная доля: {attrs.get('comfort_share', 0):g}%",
        f"Комфортный взнос: {format_money(attrs.get('comfort_money', 0))}",
        f"Красные линии стороны: {', '.join(attrs.get('red_lines', [])) if attrs.get('red_lines') else 'Нет жестких ограничений'}",
    ]
    return "\n".join(lines)


def render_player_levers(
    speaker: str,
    levers_config: list[dict],
    current_levers: dict,
    *,
    lever_overrides: dict | None = None,
) -> str:
    """Отображает компактную сводку полномочий конкретного игрока."""
    owned = [lev for lev in levers_config if is_owner(lev["owner"], speaker)]
    if not owned:
        return "В вашем прямом ведении нет отдельных параметров (влияйте на них через переговоры и требования)."

    lines = ["ВАШИ ПАРАМЕТРЫ ПРОЕКТА (меняются через own_conditions):"]
    for lev in owned:
        curr_val = current_levers.get(lev["id"], lev.get("default"))
        effect = lev.get("effect_hint") or lever_effect_summary(lev["id"], lever_overrides=lever_overrides)
        cost_info = (
            f"; эффект на бюджет: {effect}"
            if effect
            else (
                f"; списание из вашего бюджета: {format_money(lev['cost'])} (не в фонд очистных)"
                if lev.get("cost")
                else ""
            )
        )
        constraints = []
        if "allowed" in lev:
            constraints.append(f"значения: {lev['allowed']}")
        if "min_value" in lev or "max_value" in lev:
            constraints.append(f"диапазон: {lev.get('min_value')}–{lev.get('max_value')}")
        constraints_str = f"; {'; '.join(constraints)}" if constraints else ""
        lines.append(
            f"• {lev['title']} (lever_id={lev['id']}, тип={lev['type']}, сейчас={curr_val}"
            f"{constraints_str}{cost_info})"
        )
    return "\n".join(lines)


def render_other_levers(
    speaker: str,
    levers_config: list[dict],
    current_levers: dict,
    player_ids: dict[str, str],
    *,
    lever_overrides: dict | None = None,
) -> str:
    """Отображает чужие рычаги с точным владельцем (имя и player_id для condition_demands)."""
    others = [lev for lev in levers_config if not is_owner(lev["owner"], speaker)]
    if not others:
        return ""
    id_by_name = {name: pid for pid, name in player_ids.items()}
    lines = ["ЧУЖИЕ УСЛОВИЯ (меняет только владелец — запрашивай через condition_demands):"]
    for lev in others:
        curr_val = current_levers.get(lev["id"], lev.get("default"))
        owner_name = next((name for name in player_ids.values() if is_owner(lev["owner"], name)), lev["owner"])
        owner_id = id_by_name.get(owner_name, "")
        target_note = f", target={owner_id}" if owner_id else ""
        constraints = []
        if "allowed" in lev:
            constraints.append(f"значения: {lev['allowed']}")
        if "min_value" in lev or "max_value" in lev:
            constraints.append(f"диапазон: {lev.get('min_value')}–{lev.get('max_value')}")
        effect = lev.get("effect_hint") or lever_effect_summary(lev["id"], lever_overrides=lever_overrides)
        if effect:
            constraints.append(effect)
        constraints_str = f"; {'; '.join(constraints)}" if constraints else ""
        lines.append(
            f"- {lev['title']} -> владелец: {owner_name} (lever_id={lev['id']}{target_note}, "
            f"сейчас={curr_val}{constraints_str})"
        )
    return "\n".join(lines)


def render_calculator(state: dict, total_cost: float) -> str:
    player_lines = []
    for name, p_data in state["players"].items():
        c = p_data.get("contribution") or 0.0
        s = p_data.get("share") or 0.0
        spent = p_data.get("spent_on_levers", 0.0)
        delta = p_data.get("budget_delta", -spent)
        if delta != 0:
            delta_str = f", поправка бюджета от условий: {_signed_money(delta)}"
        else:
            delta_str = ""
        c_str = format_money(c) if c > 0 else "0 руб."
        player_lines.append(f"- {name}: {c_str} ({s:.1f}%{delta_str})")

    total_c, deficit = project_funding(state, total_cost)
    if deficit > 0:
        deficit_status = f"не хватает {format_money(deficit)}"
    else:
        deficit_status = "смета закрыта на 100%"

    lines = [
        f"БЮДЖЕТ ПРОЕКТА (цель: {format_money(total_cost)}, собрано: {format_money(total_c)}, статус: {deficit_status}):",
        *player_lines,
        *_funding_math_lines(state, total_cost),
    ]
    return "\n".join(lines)


def render_state(state: dict, levers_config: list[dict], total_cost: float) -> str:
    """Отрисовывает публичный Стол переговоров (бюджет + доска условий + требования)."""
    calc_block = render_calculator(state, total_cost)

    lines = [calc_block, "\nДОСКА УСЛОВИЙ ПРОТОКОЛА:"]
    current_levers = state.get("levers", {})
    lever_overrides = state.get("lever_effect_overrides")
    for lev in levers_config:
        lid = lev["id"]
        val = current_levers.get(lid, lev.get("default"))
        owner = lev["owner"]
        effect = lev.get("effect_hint") or lever_effect_summary(lid, lever_overrides=lever_overrides)
        cost_note = (
            f", {effect}"
            if effect
            else (f", расход: {format_money(lev['cost'])}" if lev.get("cost") else "")
        )

        if lev["type"] == "bool":
            status_mark = "ВКЛЮЧЕНО" if val else "НЕ ВКЛЮЧЕНО"
            lines.append(f"- [{status_mark}] {lev['title']} (владелец: {owner}{cost_note})")
        else:
            unit = " мес." if lev.get("type") == "int" else ""
            lines.append(f"- [{val}{unit}] {lev['title']} (владелец: {owner}{cost_note})")

    active_demands = [d for d in state.get("demands", []) if not d.get("withdrawn")]
    if active_demands:
        lines.append("\nТРЕБОВАНИЯ СТОРОН:")
        for d in active_demands:
            if d.get("status") == "agreed":
                status_mark = "СОГЛАСОВАНО"
            elif d.get("response") == "reject":
                status_mark = "ОТКЛОНЕНО"
            elif d.get("response") == "counter":
                status_mark = "ВСТРЕЧНОЕ"
            else:
                status_mark = "ОЖИДАЕТ"
            d_id = f"[{d['id']}] " if d.get("id") else ""
            if d.get("demand_type") == "pledge":
                lines.append(f"- {d_id}[{status_mark}] {d['from']} -> {d['target']}: взнос {format_money(d['value'])}")
            else:
                v_str = "вкл" if d.get("value") is True else ("выкл" if d.get("value") is False else str(d.get("value")))
                lines.append(f"- {d_id}[{status_mark}] {d['from']} -> {d['target']}: {d.get('title')} -> {v_str}")
    else:
        lines.append("\nТРЕБОВАНИЯ СТОРОН: активных требований нет.")

    return "\n".join(lines)


def render_draft_treaty(state: dict, levers_config: list[dict], total_cost: float) -> str:
    """Формирует текст проекта протокола для поправок и голосования без таблиц."""
    lines = [
        "Официальный проект протокола для согласования и голосования.",
        "1. Финансовый план:",
    ]
    for name, p_data in state["players"].items():
        c = p_data.get("contribution") or 0.0
        s = p_data.get("share") or 0.0
        c_str = format_money(c) if c > 0 else "0 руб."
        s_str = f"{s:g}%" if s > 0 else "0%"
        lines.append(f"- {name}: {c_str} ({s_str})")

    lines.extend(_funding_math_lines(state, total_cost))

    lines.append("\n2. Условия реализации:")
    current_levers = state.get("levers", {})
    lever_overrides = state.get("lever_effect_overrides")
    for lev in levers_config:
        lid = lev["id"]
        val = current_levers.get(lid, lev.get("default"))
        owner = lev["owner"]
        desc = lev.get("description", "")
        effect = lev.get("effect_hint") or lever_effect_summary(lid, lever_overrides=lever_overrides)
        cost_info = (
            f", {effect}"
            if effect
            else (f", расход стороны {owner}: {format_money(lev['cost'])}" if lev.get("cost") else "")
        )

        if lev["type"] == "bool":
            if val:
                desc_str = f" — {desc}." if desc else "."
                lines.append(f"- [ВКЛЮЧЕНО] {lev['title']} (владелец: {owner}{cost_info}){desc_str}")
            else:
                lines.append(f"- [НЕ ВКЛЮЧЕНО] {lev['title']} (владелец: {owner})")
        else:
            unit = " мес." if lev.get("type") == "int" else ""
            lines.append(f"- [УТВЕРЖДЕНО] {lev['title']}: {val}{unit} (владелец: {owner}{cost_info})")

    pending_demands = [d for d in state.get("demands", []) if d.get("status") == "pending" and not d.get("withdrawn")]
    if pending_demands:
        lines.append("\n3. Несогласованные требования сторон:")
        for d in pending_demands:
            d_id = f"[{d['id']}] " if d.get("id") else ""
            if d.get("demand_type") == "pledge":
                lines.append(f"- {d_id}{d['from']} -> {d['target']}: взнос {format_money(d['value'])}")
            else:
                v_str = "вкл" if d.get("value") is True else ("выкл" if d.get("value") is False else str(d.get("value")))
                lines.append(f"- {d_id}{d['from']} -> {d['target']}: {d.get('title')} ({v_str})")

    return "\n".join(lines)


def render_voter_checklist(speaker: str, profile: dict, state: dict, levers_config: list[dict], total_cost: float) -> str:
    """Формирует персональный чек-лист соответствия условиям для голосующей стороны."""
    attrs = profile.get("attrs", {})
    p_state = state.get("players", {}).get(speaker, {})
    my_contrib = p_state.get("contribution") or 0.0
    my_share = p_state.get("share") or 0.0
    my_spent_levers = p_state.get("spent_on_levers", 0.0)
    budget_delta = p_state.get("budget_delta", -my_spent_levers)
    effective_budget = p_state.get("effective_budget")
    if effective_budget is None:
        effective_budget = max(0.0, profile.get("money", 0) + budget_delta)
    base_budget = profile.get("money", 0)

    collected, deficit = project_funding(state, total_cost)
    coverage_ratio = (collected / total_cost) if total_cost > 0 else 1.0
    coverage_pct = round(coverage_ratio * 100)
    consequences_overrides = state.get("consequences_overrides")
    exec_cfg = (
        merge_model_config(consequences_overrides)["execution"]
        if consequences_overrides
        else execution_config()
    )
    min_build_ratio = float(exec_cfg["min_coverage_to_build"])
    min_build_pct = round(min_build_ratio * 100)

    limit = contribution_limit(p_state)
    financial_line = (f"Доля в управлении: {my_share:g}% (минимум: {attrs.get('min_share', 0):g}%)."
                      if limit is None else f"Доступно на взнос с учётом анкеты: {format_money(limit)}.")
    deficit_info = "ПОЛНОСТЬЮ ЗАКРЫТ (100% средств обеспечено)"
    if deficit > 0:
        if coverage_ratio < min_build_ratio:
            deficit_info = (
                f"КРИТИЧЕСКИЙ НЕДОБОР: собрано {coverage_pct}% сметы, дефицит {format_money(deficit)} "
                f"(ниже порога {min_build_pct}% — даже при принятии протокола стройка НЕ начнётся, гарантированный недострой!)"
            )
        else:
            deficit_info = (
                f"собрано {coverage_pct}% сметы, дефицит {format_money(deficit)} "
                "(принятие с умеренным дефицитом лучше полного срыва проекта, хоть и сдвигает сроки)"
            )

    lines = [
        f"ПЕРСОНАЛЬНЫЙ ЧЕК-ЛИСТ ДЛЯ СТОРОНЫ «{speaker}»:",
        f"1. Твои финансы: взнос {format_money(my_contrib)}, поправка от условий {_signed_money(budget_delta)} "
        f"(доступный бюджет {format_money(effective_budget)} при стартовом резерве {format_money(base_budget)}).",
        f"2. {financial_line}",
        f"3. Статус бюджета проекта: {deficit_info}.",
        "4. Статус ключевых нефинансовых пунктов (обрати внимание на утверждённые гарантии в разделе 2 выше):",
    ]
    current_levers = state.get("levers", {})
    for lev in levers_config:
        val = current_levers.get(lev["id"], lev.get("default"))
        l_type = lev.get("type", "bool")
        if l_type == "bool":
            val_str = "ВКЛЮЧЕНО (да)" if val is True else "НЕ ВКЛЮЧЕНО (нет)"
        elif l_type == "int":
            val_str = f"ЗАФИКСИРОВАНО ({val} мес.)" if val else "НЕ ЗАДАНО"
        elif l_type == "str":
            val_str = f"ЗАФИКСИРОВАНО ({val})" if val and str(val).lower() != "none" else "НЕ ОПРЕДЕЛЕНО"
        else:
            val_str = f"ЗАФИКСИРОВАНО ({val})" if val else "НЕ ЗАДАНО"
        lines.append(f"   - {lev['title']}: {val_str}")

    my_demands = [d for d in state.get("demands", []) if d.get("from") == speaker]
    if my_demands:
        lines.append("5. Статус твоих встречных требований к другим сторонам:")
        for d in my_demands:
            st_str = {"agreed": "СОГЛАСОВАНО", "withdrawn": "ОТОЗВАНО"}.get(d.get("status"), "НЕ СОГЛАСОВАНО")
            if d.get("demand_type") == "pledge":
                lines.append(f"   - Взнос {d['target']} ({format_money(d['value'])}): {st_str}")
            else:
                lines.append(f"   - {d.get('title')}: {st_str}")
        lines.append("   Если второстепенные пожелания (включая небольшое расхождение по взносам) не критичны и ключевые красные линии соблюдены — поддержи соглашение (for) или воздержись (abstain).")

    red_lines = ("сверь зафиксированные условия с анкетой и индивидуальной инструкцией"
                 if limit is not None else
                 ", ".join(attrs.get("red_lines", [])) or "Нет жестких ограничений (ориентируйся на общий баланс интересов)")
    lines.append(f"6. Твои обязательные красные линии: {red_lines}.")
    return "\n".join(lines)


DEMAND_DECISION_LABELS = {
    "accept": "принято",
    "reject": "отклонено",
    "counter": "встречное предложение",
}


def render_history(history: list, *, recent_limit: int | None = None) -> str:
    if not history:
        return "(начало переговоров)"
    split_at = len(history) - recent_limit if recent_limit and len(history) > recent_limit else 0
    blocks = []
    for idx, item in enumerate(history):
        action = item.get("action", {})
        act_type = action.get("type")
        speaker = item.get("speaker")
        target = item.get("target")
        target_str = f" -> {target}" if target else ""
        t_num = item.get("turn")
        compact = idx < split_at

        if act_type == "ACTION":
            app = action.get("applied", [])
            details = []
            for a in app:
                kind = a.get("kind")
                if kind == "PLEDGE":
                    c_val = a.get("contribution")
                    s_val = a.get("share", 0)
                    details.append(f"Взнос: {format_money(c_val)} ({s_val:g}%)")
                elif kind == "LEVER":
                    val_str = "ВКЛЮЧЕНО" if a.get("value") is True else ("ВЫКЛЮЧЕНО" if a.get("value") is False else str(a.get("value")))
                    details.append(f"{a.get('title')}: {val_str}")
                elif kind == "DEMAND":
                    d_type = a.get("demand_type")
                    t_p = a.get("target", "всем")
                    d_id = f" {a['id']}" if a.get("id") else ""
                    counter = f" на {a['counter_to']}" if a.get("counter_to") else ""
                    prefix = f"Встречное требование{d_id} ({counter.strip()})" if counter else f"Требование{d_id}"
                    if d_type == "pledge":
                        clamp_note = (
                            f" (ограничено бюджетом с {format_money(a['clamped_from'])})"
                            if a.get("clamped_from") is not None
                            else ""
                        )
                        details.append(f"{prefix} к {t_p}: взнос {format_money(a.get('value'))}{clamp_note}")
                    else:
                        val_str = "вкл" if a.get("value") is True else ("выкл" if a.get("value") is False else str(a.get("value")))
                        details.append(f"{prefix} к {t_p}: {a.get('title')} ({val_str})")
                elif kind == "DEMAND_RESPONSE":
                    d_id = a.get("demand_id", "")
                    decision = a.get("decision", "")
                    label = DEMAND_DECISION_LABELS.get(decision, decision)
                    details.append(f"Ответ на требование {d_id}: {label} ({decision})")
                elif kind == "DEMAND_WITHDRAWN":
                    details.append(f"Отозвано требование {a.get('demand_id', '')}")
                elif kind == "PLEDGE_ADJUSTED":
                    details.append(
                        f"Автокоррекция взноса {a.get('player')}: "
                        f"{format_money(a.get('old_contribution'))} -> {format_money(a.get('new_contribution'))}"
                    )
                elif kind == "REJECTED":
                    details.append(f"ОТКЛОНЕНО: {a.get('reason')}")
                elif kind == "AUTO_FIX":
                    continue

            if details:
                detail_str = f" [{'; '.join(details)}]"
            elif action.get("status") == "position_preserved":
                detail_str = " [заявление не внесено в протокол — подпись не поставлена]"
            else:
                detail_str = " [в протокол ничего нового не внесено]"
            msg = action.get("message", "").strip()
            if compact and len(msg) > 140:
                msg = msg[:137].rstrip() + "..."
            if msg:
                blocks.append(f"[{t_num}] {speaker}{target_str}:{detail_str} «{msg}»")
            else:
                blocks.append(f"[{t_num}] {speaker}{target_str}:{detail_str}")
        elif act_type == "VOTE":
            blocks.append(f"[{t_num}] {speaker}: VOTE {action.get('vote')} — «{action.get('comment', '')}»")
        elif act_type == "SKIPPED":
            blocks.append(f"[{t_num}] {speaker}: ход пропущен (invalid_response)")
        else:
            blocks.append(f"[{t_num}] {speaker}: {item.get('command')}")
    return "\n".join(blocks)


def format_action_badge(actions: list) -> str:
    """Формирует строку со всеми зафиксированными действиями и требованиями."""
    items = []
    for a in actions:
        k = a.get("kind")
        if k == "PLEDGE":
            items.append(f"Взнос: {format_money(a.get('contribution'))}")
        elif k == "LEVER":
            val = a.get("value")
            val_str = "да" if val is True else ("нет" if val is False else str(val))
            items.append(f"{a.get('title')}: {val_str}")
        elif k == "DEMAND":
            d_type = a.get("demand_type")
            target = a.get("target", "всем")
            if is_owner(target, a.get("from", "")):
                continue
            if d_type == "pledge":
                items.append(f"Требование к @{target}: взнос {format_money(a.get('value'))}")
            else:
                v = a.get("value")
                v_str = "вкл" if v is True else ("выкл" if v is False else str(v))
                items.append(f"Требование к @{target}: {a.get('title')} ({v_str})")
        elif k == "DEMAND_RESPONSE":
            decision = a.get("decision", "")
            label = DEMAND_DECISION_LABELS.get(decision, decision)
            items.append(f"Ответ на {a.get('demand_id', '')}: {label}")
        elif k == "PLEDGE_ADJUSTED":
            items.append(
                f"Автокоррекция {a.get('player')}: "
                f"{format_money(a.get('old_contribution'))} -> {format_money(a.get('new_contribution'))}"
            )
        elif k == "DEMAND_WITHDRAWN":
            items.append(f"Отозвано требование {a.get('demand_id', '')}")
    return f" 📝 *[{', '.join(items)}]*" if items else ""


def render_dialogue(history, state, voting_summary, total_cost, levers_config):
    total_money, deficit = project_funding(state, total_cost)

    lines = [
        "# 🏛️ ПРОТОКОЛ И СТЕНОГРАММА ОБЩЕСТВЕННЫХ СЛУШАНИЙ",
        "**Повестка:** Согласование комплексного плана реконструкции очистных сооружений и ликвидации экологического кризиса в городе N",
        f"**Состав участников:** {', '.join(state['players'].keys())}\n",
    ]

    phase1_items = [h for h in history if h.get("phase") == 1]
    phase2_items = [h for h in history if h.get("phase") == 2]
    phase3_items = [h for h in history if h.get("phase") == 3]

    if phase1_items:
        lines.append("## 📌 ЭТАП 1. Официальные вступительные заявления сторон\n")
        for h in phase1_items:
            t = h["turn"]
            sp = h["speaker"]
            act = h.get("action", {})
            if act.get("status") == "invalid_response" or act.get("type") == "SKIPPED":
                lines.append(f"**[{t}] {sp}:**\n\n> ⚠️ **Ход пропущен:** корректный ответ участника не получен.\n")
                continue
            msg = act.get("message", "")
            app = act.get("applied", [])
            badge = format_action_badge(app)
            lines.append(f"**[{t}] {sp}:**{badge}\n  «{msg}»\n")

    if phase2_items:
        lines.append("\n---\n## 💬 ЭТАП 2. Переговоры, поправки и распределение обязательств\n")
        has_announced_last_call = False
        for h in phase2_items:
            t = h["turn"]
            sp = h["speaker"]
            target = h.get("target")
            is_lc = h.get("is_last_call", False)

            if is_lc and not has_announced_last_call:
                lines.append("### 🔔 Раунд поправок\n")
                has_announced_last_call = True

            if is_lc:
                sp_label = f"**[{t}] {sp} (Поправки):**"
            elif target:
                sp_label = f"**[{t}] {sp} ➔ @{target}:**"
            else:
                sp_label = f"**[{t}] {sp}:**"

            act = h.get("action", {})
            if act.get("status") == "invalid_response" or act.get("type") == "SKIPPED":
                lines.append(f"{sp_label}\n\n> ⚠️ **Ход пропущен:** корректный ответ участника не получен.\n")
                continue
            msg = act.get("message", "")
            app = act.get("applied", [])
            badge = format_action_badge(app)
            lines.append(f"{sp_label}{badge}\n  «{msg}»\n")

    treaty_doc = render_draft_treaty(state, levers_config, total_cost)

    if phase3_items:
        lines.append("\n---\n## 📋 Проект протокола сторон, вынесенный на голосование\n")
        lines.append(treaty_doc + "\n")
        lines.append("\n---\n## 🗳️ ЭТАП 3. Поименное голосование по проекту протокола\n")
        for h in phase3_items:
            t = h["turn"]
            sp = h["speaker"]
            act = h.get("action", {})
            if act.get("status") == "invalid_response" or not act.get("vote"):
                lines.append(f"* **[{t}] {sp}:** ⚠️ **ГОЛОС НЕ ПОЛУЧЕН.**\n")
                continue
            vote = act["vote"]
            comment = act.get("comment", "")
            icon = "🟢" if vote == "ЗА" else ("🔴" if vote == "ПРОТИВ" else "⚪")
            lines.append(f"* **[{t}] {sp}:** {icon} **VOTE {vote}:** «{comment}»\n")

    passed = voting_summary.get("passed", False)
    votes_for = voting_summary.get("votes_for", 0)
    votes_against = voting_summary.get("votes_against", 0)
    votes_abstain = voting_summary.get("votes_abstain", 0)
    quorum = voting_summary.get("quorum", 5)
    majority_threshold = voting_summary.get("majority_threshold", (quorum // 2) + 1)
    deficit = voting_summary.get("deficit", deficit)
    budget_closed = voting_summary.get("budget_closed", deficit <= 0)
    lines.append("\n---\n## 📜 ИТОГОВЫЙ ПРОТОКОЛ ОБЩЕСТВЕННЫХ СЛУШАНИЙ ГОРОДА N\n")
    if passed:
        verdict = "ЕДИНОГЛАСНО" if votes_for == quorum else "БОЛЬШИНСТВОМ ГОЛОСОВ"
        lines.append(f"🎉 **СТАТУС: ПРОТОКОЛ ПРИНЯТ {verdict}!**\n")
    else:
        lines.append("❌ **СТАТУС: ПРОТОКОЛ НЕ ПРИНЯТ!**\n")
    votes = f"* **Итоги голосования:** За: **{votes_for}**, Против: **{votes_against}**, Воздержались: **{votes_abstain}**"
    lines.append(
        f"{votes} (Порог большинства: {majority_threshold} из {quorum})\n"
        f"* **Финансирование:** {format_money(total_money)} из {format_money(total_cost)} ({((total_money/total_cost)*100) if total_cost else 0:.1f}% от целевой суммы)\n"
    )
    if passed:
        if not budget_closed:
            lines.append(
                f"> ⚠️ **Примечание по финансированию:** Протокол принят при наличии остаточного дефицита в размере {format_money(deficit)}. "
                f"Дефицит передаётся в модель последствий и влияет на исполнение обязательств и срок ввода очистных.\n"
            )
    else:
        reason = (
            f"не набрано большинство голосов (За: {votes_for}, необходимо: {majority_threshold})"
            if votes_for < majority_threshold
            else "несогласованность ключевых условий"
        )
        lines.append(f"* **Причина отклонения:** {reason}.\n")

    lines.append("### 1. Согласованный финансовый план:")
    lines.append("| Участник | Согласованный взнос | Доля в проекте |")
    lines.append("| :--- | :--- | :--- |")

    total_share = 0
    for name, st in state["players"].items():
        c = st.get("contribution")
        s = st.get("share")
        c_val = c if c is not None else 0.0
        c_str = format_money(c_val)
        s_str = f"{s:g}%" if s is not None and s > 0 else "0%"
        if s:
            total_share += s
        lines.append(f"| **{name}** | {c_str} | {s_str} |")

    lines.append(f"\n* **Всего утверждено финансирования:** {format_money(total_money)} (из требуемых {format_money(total_cost)})")
    lines.append(f"* **Суммарная распределенная доля:** {total_share:g}%\n")

    lines.append("### 2. Утвержденные условия и обязательства сторон:")
    current_levers = state.get("levers", {})
    agreed_count = 0
    for lev in levers_config:
        lid = lev["id"]
        val = current_levers.get(lid, lev.get("default"))
        l_type = lev.get("type", "bool")
        title = lev.get("title", lid)
        owner = lev.get("owner", "")
        desc = lev.get("description", "")
        desc_str = f" ({desc})." if desc else "."

        icon = "⚙️"
        t_lower = title.lower()
        if "вины" in t_lower or "ответственност" in t_lower:
            icon = "⚖️"
        elif "мощност" in t_lower or "пром" in t_lower:
            icon = "🏭"
        elif "срок" in t_lower or "график" in t_lower:
            icon = "⏱️"
        elif "тариф" in t_lower or "льгот" in t_lower:
            icon = "💰"
        elif "датчик" in t_lower or "мониторинг" in t_lower:
            icon = "📡"

        if l_type == "bool":
            if val:
                lines.append(f"* ✅ **{title}:** Подтверждено стороной @{owner}{desc_str}")
            else:
                lines.append(f"* ❌ **{title}:** Не согласовано сторонами.")
        else:
            agreed_count += 1
            unit = " мес." if l_type == "int" else ""
            lines.append(f"* {icon} **{title}:** Утверждено на уровне: **{val}{unit}** (зафиксировано стороной @{owner}).")

    return "\n".join(lines)

