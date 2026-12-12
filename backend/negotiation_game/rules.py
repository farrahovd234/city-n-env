"""Проверка прав участников и атомарная подготовка хода.

prepare_player_turn возвращает новое состояние и действие, не изменяя входное.
"""

import copy
import math

from .schemas import PlayerTurn


def is_owner(owner: str, speaker: str) -> bool:
    if not owner or not speaker:
        return False
    o = owner.lower().strip()
    s = speaker.lower().strip()
    if o in s or s in o:
        return True
    role_groups = [
        {"администр", "мэр", "мэрия", "город"},
        {"пром", "холдинг", "завод", "комбинат", "предприяти"},
        {"регион", "област", "губернатор", "правительств"},
        {"жител", "горожан", "активист", "населени"},
        {"эко", "нко", "эколог"},
    ]
    for group in role_groups:
        o_match = any(w in o for w in group)
        s_match = any(w in s for w in group)
        if o_match and s_match:
            return True
    return False


def contribution_limit(player: dict) -> float | None:
    cap = player.get("contribution_cap")
    if cap is None:
        return None
    return min(cap, max(0, player["max_budget"] - player["spent_on_levers"]))


def questionnaire_game(state: dict) -> bool:
    return any("contribution_cap" in player for player in state["players"].values())


def project_funding(state: dict, cost: float) -> tuple[float, float]:
    pledges = [player["contribution"] or 0.0 for player in state["players"].values()]
    if questionnaire_game(state):
        collected = sum(round(amount * 100) for amount in pledges)
        deficit = max(0, round(cost * 100) - collected)
        return collected / 100, deficit / 100
    collected = sum(pledges)
    return collected, max(0.0, cost - collected)


def prepare_player_turn(answer: PlayerTurn, speaker: str, state: dict,
                         levers_config: list[dict], total_cost: float,
                         voting: bool = False) -> tuple[dict, dict]:
    """Проверяет ход на копии. Исходное состояние не меняется даже при ошибке."""
    names_by_id = state["player_ids"]
    if speaker not in names_by_id.values():
        raise ValueError("Неизвестный игрок")
    if answer.addressed_to is not None and answer.addressed_to not in names_by_id:
        raise ValueError("addressed_to должен содержать известный player_id")
    target = names_by_id.get(answer.addressed_to)
    if voting:
        if answer.vote is None:
            raise ValueError("На голосовании требуется for, against или abstain")
        if (answer.own_contribution_millions is not None or answer.own_levers
                or answer.addressed_to is not None):
            raise ValueError("На голосовании разрешены только speech и vote")
        return copy.deepcopy(state), {
            "type": "VOTE", "vote": {"for": "ЗА", "against": "ПРОТИВ",
                                      "abstain": "ВОЗДЕРЖАЛСЯ"}[answer.vote],
            "comment": answer.speech, "message": answer.speech, "status": "ok",
        }
    if answer.vote is not None:
        raise ValueError("Вне голосования vote должен быть null")

    candidate = copy.deepcopy(state)
    applied = []
    conditions = {lev["id"]: lev for lev in levers_config}

    def money(value, player):
        rubles = value * 1_000_000.0
        if not math.isfinite(rubles):
            raise ValueError("Сумма слишком велика")
        budget = state["players"][player].get("max_budget")
        if budget is not None and rubles > budget:
            raise ValueError(f"Взнос {player} превышает бюджет")
        return rubles

    def condition_value(lever_id, value, owner):
        lev = conditions.get(lever_id)
        if lev is None:
            raise ValueError(f"Неизвестное условие {lever_id}")
        if not is_owner(lev["owner"], owner):
            raise ValueError(f"Условие {lever_id} не принадлежит {owner}")
        expected = {"bool": bool, "int": int, "str": str}.get(lev["type"])
        if expected is None or type(value) is not expected:
            raise ValueError(f"Неверный тип значения условия {lever_id}: {value!r}; ожидается {lev['type']}")
        if "allowed" in lev and value not in lev["allowed"]:
            raise ValueError(f"Недопустимое значение условия {lever_id}")
        if expected is int and not lev.get("min_value", value) <= value <= lev.get("max_value", value):
            raise ValueError(f"Значение {lever_id} вне допустимого диапазона")
        return lev

    if answer.own_contribution_millions is not None:
        value = money(answer.own_contribution_millions, speaker)
        candidate["players"][speaker].update(
            contribution=value, share=round(value / total_cost * 100, 2) if total_cost else 0.0)
        applied.append({"kind": "PLEDGE", "player": speaker, "contribution": value,
                        "share": candidate["players"][speaker]["share"]})
    for lever_id, value in answer.own_levers.items():
        lev = condition_value(lever_id, value, speaker)
        candidate["levers"][lever_id] = value
        applied.append({"kind": "LEVER", "lever_id": lever_id,
                        "title": lev["title"], "value": value})
    # Пересчитываем расходы по всем включённым собственным условиям.
    player = candidate["players"][speaker]
    player["spent_on_levers"] = sum(
        float(lev.get("cost", 0)) for lev in levers_config
        if is_owner(lev["owner"], speaker)
        and (candidate["levers"].get(lev["id"]) is True
             or (type(candidate["levers"].get(lev["id"])) is int
                 and candidate["levers"][lev["id"]] > 0)))
    limit = contribution_limit(player)
    if limit is not None and (player["contribution"] or 0) > limit:
        raise ValueError(
            f"Взнос {speaker} превышает допустимый потолок {limit / 1_000_000:g} млн ₽ "
            f"(потолок анкеты: {player['contribution_cap'] / 1_000_000:g} млн ₽; "
            f"подвоз воды: {candidate['levers'].get('water_supply')}; "
            f"затраты на условия: {player['spent_on_levers'] / 1_000_000:g} млн ₽)."
        )

    return candidate, {"type": "ACTION", "message": answer.speech,
                       "target": target, "applied": applied, "status": "ok"}

