"""Public illustration lookup and domain code mappings."""

from pathlib import Path

from consequences_model.catalog import OUTCOMES

from .scenario import ROLES, ROOT


ROLE_BY_NAME = {role["player_name"]: role["player_id"] for role in ROLES}
VOTES = {"ЗА": "for", "ПРОТИВ": "against", "ВОЗДЕРЖАЛСЯ": "abstain", None: None}


def illustration(outcome_id: str) -> Path | None:
    # Preserve image URLs already present in exported reports.
    if outcome_id in OUTCOMES or outcome_id in {"holding_paid", "city_paid"}:
        path = ROOT / "assets" / "consequences" / f"{outcome_id}.png"
        if path.is_file():
            return path
    return None
