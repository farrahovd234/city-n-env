"""Предложения по анкете для ходов, в которых агент сохранил позицию."""

from copy import deepcopy
from dataclasses import dataclass
from itertools import combinations

from .report import exact_money
from .rules import contribution_limit, prepare_player_turn, project_funding
from .schemas import Demand, DemandResponse, PlayerTurn


MILLION = 1_000_000
FUNDING_PROGRESS = {
    "city_administration": "Город свою часть добавил. Остальным сторонам осталось собрать {amount}.",
    "industrial_holding": "Теперь для полного финансирования стройки нужен ещё вклад в {amount}.",
    "regional_government": "После подтверждения областной доли в смете остаётся дефицит {amount}.",
}
CONFIRM_FUNDING_OFFER = "confirm_funding_offer"
FUNDING_OFFER_CONDITIONS = {
    "water_supply": ("подвоз воды", "city_administration", "city_residents"),
    "tax_relief": ("налоговые льготы", "regional_government", "industrial_holding"),
}


def compatible_funding_plan(state, roles, cost, objections, *, minimum=None, use_limits=False):
    """Подбирает взносы при совместимых условиях, учитывая выбранные пределы."""
    pledges = {name: player["contribution"] or 0 for name, player in state["players"].items()}
    if not project_funding(state, cost)[1]:
        if minimum and pledges[minimum[0]] < minimum[1]:
            return None
        return pledges if not any(objections(role_id, state) for role_id in roles) else None

    floors = pledges.copy()
    if minimum:
        name, amount = minimum
        floors[name] = max(pledges[name], amount)
    goal = round(cost * 100)
    if sum(round(value * 100) for value in floors.values()) > goal:
        return None

    rejected_pledges = {item["target"] for item in state["demands"]
                        if item["demand_type"] == "pledge" and item.get("response") == "reject"
                        and item["status"] == "pending"}
    projected = deepcopy(state)
    ceilings = pledges.copy()
    for role_id, name in state["player_ids"].items():
        answers = roles[role_id]
        if name in rejected_pledges:
            continue
        player = projected["players"][name]
        ceiling = contribution_limit(player)
        needs_relief = (role_id == "industrial_holding" and answers["tax_relief"]
                        and not projected["levers"]["tax_relief"])
        if not use_limits or needs_relief:
            ceiling = min(ceiling, answers.get("comfort_money", 0) * MILLION)
        ceilings[name] = max(pledges[name], ceiling)
        player["contribution"] = ceilings[name]

    collected, deficit = project_funding(projected, cost)
    if (deficit or any(ceilings[name] < floor for name, floor in floors.items())
            or any(objections(role_id, projected) for role_id in roles)):
        return None

    preferred = floors.copy()
    for item in state["demands"]:
        if item["demand_type"] == "pledge" and item["status"] == "pending" and not item.get("response"):
            target, amount = item["target"], item["value"]
            if amount <= ceilings[target]:
                preferred[target] = max(preferred[target], amount)

    def allocate(minimums):
        # Сокращаем излишек в обратном порядке ходов, сохраняя смету и красные линии.
        surplus = round(collected * 100) - goal
        for name, ceiling in ceilings.items():
            projected["players"][name]["contribution"] = ceiling
        for name in reversed(tuple(projected["players"])):
            player = projected["players"][name]
            top = round(ceilings[name] * 100)
            left, right = 0, min(surplus, top - round(minimums[name] * 100))
            while left < right:
                cut = (left + right + 1) // 2
                player["contribution"] = (top - cut) / 100
                if any(objections(role_id, projected) for role_id in roles):
                    right = cut - 1
                else:
                    left = cut
            player["contribution"] = (top - left) / 100
            surplus -= left
        if surplus == 0:
            return {name: player["contribution"] for name, player in projected["players"].items()}
        return None

    return allocate(preferred) or allocate(floors)


@dataclass(frozen=True)
class FundingOffer:
    contributions: dict[str, float]
    conditions: dict[str, str]

    def describe(self):
        shares = ", ".join(f"{name} — {exact_money(amount)}" for name, amount in self.contributions.items() if amount)
        conditions = ", ".join(FUNDING_OFFER_CONDITIONS[key][0] for key in self.conditions)
        prerequisites = f" Условия этого варианта: {conditions}." if conditions else ""
        return (f"Вариант для торга в пределах потолков: {shares}.{prerequisites} "
                "Каждая сторона подтверждает свою часть отдельно.")

    def changes_for(self, state, speaker):
        amount = self.contributions[speaker]
        pledge = amount if amount != (state["players"][speaker]["contribution"] or 0) else None
        conditions = {key: True for key, owner in self.conditions.items()
                      if owner == speaker and not state["levers"][key]}
        return pledge, conditions

    def covers(self, demand):
        if demand["demand_type"] == "pledge":
            return self.contributions[demand["target"]] >= demand["value"]
        return demand["value"] is True and demand["lever_id"] in self.conditions

    def describe_part(self, state, speaker):
        pledge, conditions = self.changes_for(state, speaker)
        parts = [f"взнос {exact_money(pledge)}"] if pledge is not None else []
        parts.extend(FUNDING_OFFER_CONDITIONS[key][0] for key in conditions)
        return ", ".join(parts)


def conditional_funding_offer(state, roles, levers, cost, objections):
    """Проверяет предложения на копии проекта для обсуждения совместной сделки."""
    collected, deficit = project_funding(state, cost)
    if not deficit and not any(objections(role_id, state) for role_id in roles):
        return None

    requested = []
    for lever, (_, owner_id, interested_id) in FUNDING_OFFER_CONDITIONS.items():
        if state["levers"][lever]:
            continue
        owner = state["player_ids"][owner_id]
        demands = [item for item in state["demands"] if item["lever_id"] == lever and item["target"] == owner
                   and item["value"] is True and item["status"] == "pending"]
        # Анкета может подсказать предмет торга ещё до формального запроса. Ответ владельца имеет приоритет.
        if any(item.get("response") == "reject" for item in demands):
            continue
        if not any(not item.get("response") for item in demands) and (demands or not roles[interested_id][lever]):
            continue
        answers = roles[owner_id]
        if lever == "tax_relief" and not answers["tax_relief"]:
            continue
        requested.append((lever, owner))

    lever_costs = {item["id"]: item.get("cost", 0) for item in levers}
    for count in range(len(requested), -1, -1):
        for selected in combinations(requested, count):
            projected = state
            for lever, owner in selected:
                player = projected["players"][owner]
                pledge = None
                lever_cost = lever_costs.get(lever, 0)
                if lever_cost > 0:
                    budget = {**player, "spent_on_levers": player["spent_on_levers"] + lever_cost}
                    limit = contribution_limit(budget)
                    # Только эта уступка может снизить прежний взнос и только до нового потолка.
                    if (player["contribution"] or 0) > limit:
                        pledge = limit / MILLION
                proposal = PlayerTurn(speech="Вариант для обсуждения.", vote=None, own_contribution_millions=pledge,
                                      own_levers={lever: True}, demands=[], responses=[],
                                      withdrawn_demands=[], addressed_to=None)
                try:
                    projected, _ = prepare_player_turn(proposal, owner, projected, levers, cost)
                except ValueError:
                    break
            else:
                # При собранной смете оставляем обычный ответ на уступку, не затрагивающую взносы.
                if not deficit and project_funding(projected, cost)[0] == collected:
                    continue
                plan = compatible_funding_plan(projected, roles, cost, objections, use_limits=True)
                if plan:
                    return FundingOffer(plan, dict(selected))
    return None


@dataclass(frozen=True)
class NegotiatedMove:
    answer: PlayerTurn
    state: dict
    action: dict
    comment: str = ""


def add_pledge_requirements(move, requests, *, speaker, before, levers, cost):
    pending = [request for request in requests
               if not any(demand["from"] == speaker and demand["target_id"] == request.target
                          and demand["demand_type"] == "pledge"
                          and demand["value"] >= request.value * MILLION for demand in move.state["demands"])]
    if not pending:
        return move
    answer = move.answer.model_copy(update={"demands": [*move.answer.demands, *pending]})
    state, action = prepare_player_turn(answer, speaker, before, levers, cost)
    return NegotiatedMove(answer, state, action, move.comment)


def confirm_funding_offer(offer, answer, *, role_id, before, levers, cost, objections):
    """Применяет только явно выбранную часть выступающей стороны."""
    if (answer.own_contribution_millions is not None or answer.own_levers or answer.responses
            or answer.demands or answer.withdrawn_demands):
        return None
    speaker = before["player_ids"][role_id]
    pledge, conditions = offer.changes_for(before, speaker)
    if pledge is None and not conditions:
        return None
    chosen = answer.model_copy(update={"own_contribution_millions": pledge / MILLION if pledge is not None else None,
                                       "own_levers": conditions})
    try:
        state, action = prepare_player_turn(chosen, speaker, before, levers, cost)
    except ValueError:
        return None
    # Владелец льготы проверяет фактически предложенный взнос холдинга и срок из проекта.
    if conditions and set(objections(role_id, state)) - set(objections(role_id, before)):
        return None
    return NegotiatedMove(chosen, state, action)


def _explicit_reply_context(answer, state):
    rejected_ids = {response.demand_id for response in answer.responses if response.decision == "reject"}
    details = []
    for demand in state["demands"]:
        if demand["id"] not in rejected_ids:
            continue
        if demand["demand_type"] == "pledge":
            amount = state["players"][demand["target"]]["contribution"] or 0
            if answer.own_contribution_millions is None and amount < demand["value"]:
                details.append(f"В проекте сохраняем взнос {exact_money(amount)} вместо запрошенных {exact_money(demand['value'])}.")
        elif demand["lever_id"] == "plant_mode":
            details.append(f"Сохраняем работу предприятия на {state['levers']['plant_mode']} мощности.")
        elif demand["lever_id"] == "timeline":
            details.append(f"По текущему графику сохраняем срок реконструкции {state['levers']['timeline']} мес.")
        else:
            details.append(f"Пока сохраняем условия действующего проекта по пункту «{demand['title']}».")
    return " ".join(details)


def priority_request(state, speaker):
    addressed = [item for item in state["demands"] if item["target"] == speaker and item["status"] == "pending"]
    rejected = {(item["demand_type"], item["lever_id"], item["value"])
                for item in addressed if item.get("response") == "reject"}
    pending = [item for item in addressed if not item.get("response")
               and (item["demand_type"], item["lever_id"], item["value"]) not in rejected]
    if not pending:
        return None
    first = pending[0]
    if first["lever_id"] == "timeline":
        # Кратчайший срок удовлетворяет и остальным запросам по сроку.
        return min((item for item in pending if item["lever_id"] == "timeline"), key=lambda item: item["value"])
    return first


def pending_reply(incoming, state, *, final=False):
    author = incoming["from"]
    if incoming["demand_type"] == "pledge":
        player = state["players"][incoming["target"]]
        current = player["contribution"] or 0
        requested = incoming["value"]
        if final:
            limit = contribution_limit(player)
            reason = (f"Запрошенные {exact_money(requested)} выше нашего потолка в {exact_money(limit)}."
                      if limit is not None and requested > limit else "Поправку к взносу пока не согласовали.")
            return f"К голосованию с нашей стороны в проекте остаётся {exact_money(current)}. {reason}"
        return (f"По запросу стороны «{author}» на {exact_money(requested)} "
                f"в проекте пока сохраняется взнос {exact_money(current)}.")
    lever = incoming["lever_id"]
    if lever == "water_supply" and incoming["value"] is True:
        return (f"Сторона «{author}» просит организовать подвоз питьевой воды. "
                "В проекте подвоз пока не предусмотрен.")
    if lever == "timeline":
        return (f"Сторона «{author}» предлагает срок {incoming['value']} мес. "
                f"В проекте сейчас {state['levers'][lever]} мес.")
    if lever == "plant_mode":
        if final:
            return (f"По предложению стороны «{author}» о смене режима пока нет согласия. "
                    f"На голосование идёт режим {state['levers'][lever]} мощности.")
        return (f"Сторона «{author}» предлагает режим {incoming['value']} мощности. "
                f"В проекте сейчас {state['levers'][lever]}.")
    return f"Запрос стороны «{author}» по пункту «{incoming['title']}» пока не согласован."


def advance_negotiation(move, *, phase, role_id, roles, before, levers, cost, objections,
                        requests, offer=None, confirmed_offer=False):
    """Проводит доступный ход роли по её анкете через штатный валидатор."""
    answer = move.answer
    if answer.responses:
        comment = _explicit_reply_context(answer, move.state)
        return NegotiatedMove(answer, move.state, move.action, comment)
    speaker = before["player_ids"][role_id]

    def amend(comment="", **fields):
        answer = move.answer.model_copy(update=fields)
        try:
            state, action = prepare_player_turn(answer, speaker, before, levers, cost)
        except ValueError:
            return None
        return NegotiatedMove(answer, state, action, comment)

    incoming = priority_request(before, speaker) if phase != "Вступление" else None
    if incoming:
        identifier = incoming["id"]
        value = incoming["value"]
        lever = incoming["lever_id"]
        author_id = next(key for key, name in before["player_ids"].items() if name == incoming["from"])
        recipient = answer.addressed_to or author_id
        accept = [DemandResponse(demand_id=identifier, decision="accept")]
        is_pledge = incoming["demand_type"] == "pledge"
        own_decision = answer.own_contribution_millions is not None if is_pledge else lever in answer.own_levers
        if own_decision:
            if accepted := amend(responses=accept, addressed_to=recipient):
                return accepted
        limit = contribution_limit(before["players"][speaker]) if is_pledge else None
        if own_decision or confirmed_offer or (limit is not None and value > limit):
            comment = pending_reply(incoming, move.state, final=phase == "Последний раунд")
            return NegotiatedMove(answer, move.state, move.action, comment)
        if offer and offer.covers(incoming):
            request = f"запрос стороны «{incoming['from']}» ({incoming['title']})"
            comment = (f"К голосованию оставляем {request} открытым и сохраняем свою часть проекта."
                       if phase == "Последний раунд" else f"Предлагаем обсудить {request} вместе с вариантом по взносам.")
            return NegotiatedMove(answer, move.state, move.action, comment)
        if is_pledge:
            plan = compatible_funding_plan(move.state, roles, cost, objections, minimum=(speaker, value))
            # Сумма требования задаёт нижнюю границу взноса в совместимом плане.
            accepted = (amend(responses=accept, own_contribution_millions=plan[speaker] / MILLION,
                              addressed_to=recipient) if plan is not None else None)
            reason = f"Сейчас не можем подтвердить запрошенные {exact_money(value)} в составе общего плана взносов."
        else:
            accepted = amend(responses=accept, own_levers={**answer.own_levers, lever: value}, addressed_to=recipient)
            introduced = (set(objections(role_id, accepted.state)) - set(objections(role_id, move.state))
                          if accepted else set())
            if introduced:
                accepted = None
            if accepted and lever in {"water_supply", "tax_relief"} and not roles[role_id].get(lever):
                # Уступка допустима при совместимом обеспеченном плане.
                if compatible_funding_plan(accepted.state, roles, cost, objections) is None:
                    accepted = None
            if lever == "plant_mode":
                current = move.state["levers"][lever]
                reason = f"Запрос касается {value} мощности. По нашей позиции сохраняем работу предприятия на {current}."
            elif introduced:
                reason = f"При такой поправке {', '.join(sorted(introduced)).rstrip('.')}."
            elif lever == "water_supply":
                reason = "Подвоз требует отдельного финансирования. При текущем распределении обязательств мы не можем его подтвердить."
            elif lever == "tax_relief":
                reason = "Для такой уступки сначала нужен общий план взносов, который область сможет поддержать."
            else:
                reason = "В текущем проекте наша сторона не готова взять на себя это обязательство."
        if accepted:
            return accepted
        rejected = amend(reason, responses=[DemandResponse(demand_id=identifier, decision="reject")],
                         addressed_to=recipient)
        if rejected:
            return rejected

    if answer.own_contribution_millions is not None or answer.own_levers or answer.demands or answer.withdrawn_demands:
        return move

    if phase != "Вступление" and offer is None:
        plan = compatible_funding_plan(move.state, roles, cost, objections)
        pledge = move.state["players"][speaker]["contribution"] or 0
        if plan is not None and plan[speaker] > pledge:
            funded = amend(own_contribution_millions=plan[speaker] / MILLION)
            if funded:
                _, deficit = project_funding(funded.state, cost)
                template = FUNDING_PROGRESS.get(role_id, "После нашей поправки осталось собрать {amount}.")
                comment = (template.format(amount=exact_money(deficit)) if deficit else
                           "Этим взносом закрываем остаток сметы.")
                return NegotiatedMove(funded.answer, funded.state, funded.action, comment)

    if requests:
        item = requests[0]
        demand = Demand(target=item["target"], demand_type="lever", lever_id=item["lever_id"],
                        value=item["value"], text="Требование по анкете", counter_to=None)
        requested = amend(demands=[*move.answer.demands, demand], addressed_to=demand.target)
        if requested:
            return requested
    return move
