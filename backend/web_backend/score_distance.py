"""Draft distance between the current protocol and role questionnaire targets."""

import json
import re
from pathlib import Path


ROOT = Path(__file__).parent
IDEAL_FILES = {
    "concession": "ideal_questionaries_concession.json",
    "greed": "ideal_questionaries_greed.json",
}
OWN_MONEY_RANGE = {
    "city_administration": 30,
    "industrial_holding": 180,
    "regional_government": 90,
}
DEMAND_ROLE = {
    "holding_demand": "industrial_holding",
    "holding_min": "industrial_holding",
    "region_demand": "regional_government",
}


def _distance(field: str, target, actual, role_id: str, *, money_limit: float | None = None) -> float:
    if field == "guilt":
        if role_id == "regional_government":
            return 0.0 if (actual == "shared") == (target == "shared") else 1.0
        order = ("holding", "shared", "city")
        return abs(order.index(actual) - order.index(target)) / 2
    if field in DEMAND_ROLE:
        minimum = int(re.search(r"\d+", target).group())
        return max(0.0, min(1.0, (minimum - actual) / minimum))
    if field == "comfort_money":
        limit = money_limit or OWN_MONEY_RANGE[role_id]
        share = max(0.0, min(1.0, actual / limit))
        return share if target == 0 else 1.0 - share
    if field == "timeline":
        return min(1.0, abs(actual - target) / 24)
    return 0.0 if actual == target else 1.0


def score_distances(state: dict) -> dict[str, dict[str, dict]]:
    """Return 0..100 closeness per role and benchmark, with field details.

    Unfilled contributions count as missing progress; weights come from the
    benchmark JSON and stay fixed throughout the negotiation.
    """
    results = {role_id: {} for role_id in state["player_ids"]}
    for benchmark, filename in IDEAL_FILES.items():
        ideal = json.loads((ROOT / filename).read_text(encoding="utf-8-sig"))
        excluded = set(ideal["excluded_from_score"])
        weights = ideal.get("field_weights", {})
        for role_id, targets in ideal["roles"].items():
            details = {}
            for field, target in targets.items():
                if field in excluded:
                    continue
                if field in DEMAND_ROLE:
                    target_role = DEMAND_ROLE[field]
                    name = state["player_ids"][target_role]
                    amount = state["players"][name]["contribution"]
                    actual = None if amount is None else amount / 1_000_000
                elif field == "comfort_money":
                    name = state["player_ids"][role_id]
                    amount = state["players"][name]["contribution"]
                    actual = None if amount is None else amount / 1_000_000
                else:
                    actual = state["levers"].get(field)
                if actual is None:
                    details[field] = 1.0
                    continue
                money_limit = (10 if role_id == "city_administration" and state["levers"].get("water_supply")
                               else None)
                details[field] = round(_distance(field, target, actual, role_id,
                                                 money_limit=money_limit), 4)
            total_weight = sum(weights.get(field, 1) for field in details)
            weighted_distance = sum(distance * weights.get(field, 1) for field, distance in details.items())
            score = round(100 * (1 - weighted_distance / total_weight), 1) if details else None
            results[role_id][benchmark] = {"closeness": score, "distances": details}
    return results


def objective_protocol_distances(state: dict) -> dict[str, float]:
    """Distance of each current protocol item from the public outcome targets."""
    ideal = json.loads((ROOT / "state_obje.json").read_text(encoding="utf-8-sig"))
    result = {}
    paid = sum((player["contribution"] or 0) for player in state["players"].values()) / 1_000_000
    target_total = ideal["funding_target_millions"]
    result["project_funding"] = round(max(0.0, min(1.0, (target_total - paid) / target_total)), 4)
    for role_id, name in state["player_ids"].items():
        contribution = state["players"][name]["contribution"]
        target = ideal["funding_by_role_millions"].get(role_id)
        if contribution is not None and target is not None:
            actual = contribution / 1_000_000
            result[f"funding:{role_id}"] = (round(max(0.0, min(1.0, (target - actual) / target)), 4)
                                                    if target else 0.0)
    for field, target in ideal["levers"].items():
        if target is None or field not in state["levers"]:
            continue
        actual = state["levers"][field]
        result[field] = (round(min(1.0, abs(actual - target) / 24), 4)
                         if field == "timeline" else 0.0 if actual == target else 1.0)
    return result
