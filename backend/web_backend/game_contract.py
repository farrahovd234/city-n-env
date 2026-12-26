"""Settings validation and projections for the interactive game API."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from consequences_model import forecast
from consequences_model.catalog import HORIZON_MONTHS, TIMELINE_MONTHS
from economy import lever_cost_rub, spent_on_role_levers_rub
from negotiation_game.defaults import get_default_levers
from negotiation_game.ovos import assess_procedural_ovos
from negotiation_game.rules import is_owner
from scenarios import scenario_lever_overrides

from .questionnaires import (
    MILLION,
    QUESTIONNAIRES,
    build_strategy,
    questionnaire_answers,
    questionnaires_for_scenario,
)
from .results import ROLE_BY_NAME, VOTES, illustration
from .scenario import (
    ROLES,
    game_settings,
    max_dialogue_messages,
    public_scenario,
    resolve_scenario_id,
    scenario_roles,
)


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


Answer = StrictBool | StrictInt | StrictStr
SetupMode = Literal["manual", "automatic"]
Vote = Literal["for", "against", "abstain"]
SPEECH_PHASES = {"positions", "negotiation", "amendments"}
MAX_DIALOGUE_MESSAGES = max_dialogue_messages(game_settings()["max_rounds"])
CONDITIONAL_COMMITMENTS = {"tax_relief", "protest_moratorium"}
LEVERS = get_default_levers()
ROLE_LEVERS = {role["player_id"]: [lever for lever in LEVERS if is_owner(lever["owner"], role["player_name"])]
               for role in ROLES}


class ManualSettings(RequestBody):
    mode: Literal["manual"]
    scenario_id: StrictStr | None = None
    answers: dict[str, dict[str, Answer]]


class AutomaticSettings(RequestBody):
    mode: Literal["automatic"]
    scenario_id: StrictStr | None = None


SetupSettings = Annotated[ManualSettings | AutomaticSettings, Field(discriminator="mode")]


class FieldError(BaseModel):
    path: list[str | int]
    message: str


class ApiError(BaseModel):
    code: str
    message: str
    field_errors: list[FieldError] = Field(default_factory=list)


class ConditionSchema(BaseModel):
    id: str
    label: str
    description: str
    type: Literal["boolean", "integer", "string"]
    required: bool
    default: StrictBool | StrictInt | StrictStr
    cost_rub: int
    allowed: list[StrictBool | StrictInt | StrictStr] | None = None
    min_value: int | None = None
    max_value: int | None = None


class RoleSettingsSchema(BaseModel):
    pledged_rub_max: int
    conditions: list[ConditionSchema]


class Role(BaseModel):
    id: str
    name: str
    interest: str


class QuestionnaireOption(BaseModel):
    value: Answer
    label: str


class QuestionnaireRange(BaseModel):
    minimum: int
    maximum: int
    unit: str


class QuestionnaireField(BaseModel):
    id: str
    label: str
    hint: str | None
    options: list[QuestionnaireOption]
    required: bool
    number_range: QuestionnaireRange | None = Field(default=None, exclude_if=lambda value: value is None)


class Questionnaire(BaseModel):
    fields: list[QuestionnaireField]
    defaults: dict[str, Answer]


class RoleBriefing(BaseModel):
    hook_ui: str
    goal_title_ui: str
    kpi_goal_ui: str
    focus_metrics: list[str]


class ScenarioCard(BaseModel):
    id: str
    title: str
    tagline: str
    difficulty: str
    difficulty_label: str
    prologue_ui: str
    dilemma_ui: str
    economy_preset_id: str
    project_cost_millions: int
    budgets_millions: dict[str, int]
    total_reserves_millions: int
    aggravating_conditions_ui: list[str]
    role_briefings: dict[str, RoleBriefing]


class ScenariosResponse(BaseModel):
    default_scenario: str
    scenarios: list[ScenarioCard]


class Scenario(BaseModel):
    scenario_id: str | None = None
    scenario_title: str | None = None
    title: str
    briefing: str
    version: str
    role_order: list[str]
    roles: list[Role]
    total_cost_rub: int
    max_bargaining_turns: int
    max_dialogue_messages: int = MAX_DIALOGUE_MESSAGES
    questionnaires: dict[str, Questionnaire] = Field(
        default_factory=lambda: {key: Questionnaire.model_validate(value) for key, value in QUESTIONNAIRES.items()})
    role_settings_schema: dict[str, RoleSettingsSchema]


class SavedRoleSettings(BaseModel):
    role_id: str
    pledged_rub: Annotated[StrictInt, Field(ge=0)]
    conditions: dict[str, StrictBool | StrictInt | StrictStr]
    strategy: str | None = None
    answers: dict[str, Answer] | None = Field(default=None, exclude_if=lambda value: value is None)
    spent_on_conditions_rub: int


class SavedSettings(BaseModel):
    roles: list[SavedRoleSettings]
    setup_mode: SetupMode | None = Field(default=None, exclude_if=lambda value: value is None)
    scenario_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


Phase = Literal["positions", "negotiation", "amendments", "preparing_protocol", "forecasting", "voting",
                "calculating_result"]


class Message(BaseModel):
    message_id: str
    turn_id: str
    role_id: str
    phase: Phase
    content: str
    skipped: bool = Field(default=False, exclude_if=lambda value: not value)


class Funding(BaseModel):
    role_id: str
    amount_rub: int | float


class ProtocolItem(BaseModel):
    item_id: str
    title: str
    description: str
    responsible_role_ids: list[str]
    funding: list[Funding]
    value: StrictBool | StrictInt | StrictStr | None = None


class GameProtocol(BaseModel):
    version: int
    items: list[ProtocolItem]
    ovos_status: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    warnings: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


class FinancialLoad(BaseModel):
    role_id: str
    budget_rub: float | None
    pledged_rub: float
    spent_on_conditions_rub: float
    committed_rub: float
    budget_used_percent: float | None
    over_budget_rub: float | None


class Projection(BaseModel):
    protocol_version: int
    basis: Literal["proposed_protocol", "accepted_protocol", "no_agreement"]
    period_months: int
    scenario_id: str | None = None
    scenario_title: str | None = None
    outcome_title: str
    executed_rub: float
    commissioning_month: int | None
    herald_text: str
    image_url: str | None
    model_version: int | None = None
    financial_load: list[FinancialLoad] = Field(default_factory=list)
    report_markdown: str | None = None
    ovos_review: dict | None = None
    metrics: dict | None = None
    kpis: dict[str, dict] | None = None
    role_fates: dict[str, dict] | None = None
    public_discussion_protocol: list[dict] | None = None


class RoleVote(BaseModel):
    role_id: str
    vote: Vote


class VoteSummary(BaseModel):
    for_count: int = Field(alias="for")
    against: int
    abstain: int
    votes: list[RoleVote]


class GameSnapshot(BaseModel):
    game_id: str
    status: Literal["draft", "running", "completed", "cancelled", "failed"]
    phase: Phase | None
    pause_state: Literal["none", "requested", "paused"]
    last_event_id: int
    expires_at: str
    available_actions: list[str]
    scenario: Scenario
    settings: SavedSettings
    current_role_id: str | None
    messages: list[Message]
    protocol: GameProtocol | None
    forecast: Projection | None
    protocol_status: Literal["pending", "accepted", "rejected"]
    vote_summary: VoteSummary | None
    result: Projection | None
    error: ApiError | None


class MessageCreated(BaseModel):
    event_id: int
    type: Literal["message.created"]
    payload: Message


class StateChanged(BaseModel):
    event_id: int
    type: Literal["settings.saved", "phase.changed", "turn.started", "pause.changed",
                  "vote.closed", "game.completed", "game.cancelled", "game.failed"]
    payload: dict


class EventPage(BaseModel):
    events: list[Annotated[MessageCreated | StateChanged, Field(discriminator="type")]]
    next_cursor: int
    has_more: bool


ERROR_RESPONSES = {status: {"model": ApiError} for status in (404, 409, 422)}


def settings_schema(scenario_id: str | None = None) -> dict:
    resolved = resolve_scenario_id(scenario_id)
    roles = scenario_roles(resolved)
    lever_overrides = scenario_lever_overrides(resolved)
    return {role["player_id"]: {
        "pledged_rub_max": int(role["budget_millions"] * MILLION),
        "conditions": [{"id": item["id"], "label": item["title"], "description": item["description"],
                        "type": {"bool": "boolean", "int": "integer", "str": "string"}[item["type"]],
                        "required": False, "default": item["default"],
                        "cost_rub": int(lever_cost_rub(item["id"], lever_overrides=lever_overrides)),
                        **{key: item[key] for key in ("allowed", "min_value", "max_value") if key in item}}
                       for item in ROLE_LEVERS[role["player_id"]]],
    } for role in roles}


def scenario_contract(overrides: dict | None = None, *, scenario_id: str | None = None) -> dict:
    resolved = resolve_scenario_id(scenario_id)
    roles = scenario_roles(resolved)
    return {
        **public_scenario(overrides, scenario_id=resolved),
        "version": "2",
        "role_order": [role["player_id"] for role in roles],
        "role_settings_schema": settings_schema(resolved),
        "questionnaires": questionnaires_for_scenario(resolved),
    }


def default_settings(scenario_id: str | None = None) -> dict:
    resolved = resolve_scenario_id(scenario_id)
    return {
        "scenario_id": resolved,
        "roles": [{"role_id": role_id, "pledged_rub": 0, "strategy": None,
                   "conditions": {lever["id"]: lever["default"] for lever in levers},
                   "spent_on_conditions_rub": 0} for role_id, levers in ROLE_LEVERS.items()],
    }


def questionnaire_levers(scenario_id: str | None = None) -> list[dict]:
    resolved = resolve_scenario_id(scenario_id)
    lever_overrides = scenario_lever_overrides(resolved)
    minimum, maximum = TIMELINE_MONTHS
    result = []
    for lever in get_default_levers(lever_overrides=lever_overrides):
        updated = {**lever, "cost": int(lever["cost"])}
        if lever["id"] == "timeline":
            updated["min_value"] = minimum
            updated["max_value"] = maximum
            updated["description"] = (
                f"Срок ввода очистных сооружений в месяцах. Допустимы целые числа от {minimum} до {maximum}."
            )
        result.append(updated)
    return result


def spent_on_conditions(role_id: str, values: dict, *, scenario_id: str | None = None) -> int:
    lever_overrides = scenario_lever_overrides(resolve_scenario_id(scenario_id))
    return spent_on_role_levers_rub(role_id, values, lever_overrides=lever_overrides)


def validate_setup_settings(
    settings: SetupSettings,
    *,
    fallback_scenario_id: str | None = None,
) -> tuple[dict, list]:
    requested_scenario = settings.scenario_id if settings.scenario_id is not None else fallback_scenario_id
    try:
        scenario_id = resolve_scenario_id(requested_scenario)
    except KeyError:
        return {}, [{"path": ["scenario_id"], "message": f"Неизвестный сценарий: {requested_scenario!r}."}]
    questionnaires = questionnaires_for_scenario(scenario_id)
    if isinstance(settings, AutomaticSettings):
        answers = {role_id: data["defaults"] for role_id, data in questionnaires.items()}
    else:
        answers = settings.answers
    answers, errors = questionnaire_answers(answers, scenario_id=scenario_id)
    if errors:
        return {}, errors

    roles = []
    for role in scenario_roles(scenario_id):
        role_id = role["player_id"]
        values = answers[role_id]
        levers = ROLE_LEVERS[role_id]
        # Условия протокола начинают с дефолтных значений; модели согласуют их самостоятельно.
        conditions = {
            lever["id"]: (
                values[lever["id"]]
                if lever["id"] in values and lever["id"] not in CONDITIONAL_COMMITMENTS
                else lever["default"]
            )
            for lever in levers
        }
        roles.append({
            "role_id": role_id,
            "answers": values,
            "conditions": conditions,
            "pledged_rub": values.get("start_money", 0) * MILLION,
            "strategy": build_strategy(role_id, values, levers, role["budget_millions"], scenario_id=scenario_id),
            "spent_on_conditions_rub": spent_on_conditions(role_id, conditions, scenario_id=scenario_id),
        })
    return {"setup_mode": settings.mode, "scenario_id": scenario_id, "roles": roles}, []


def make_protocol(state: dict, levers: list[dict]) -> dict:
    funding = [{"role_id": role_id, "amount_rub": state["players"][name]["contribution"] or 0}
               for role_id, name in state["player_ids"].items()]
    items = [{"item_id": "project_funding", "title": "Финансирование проекта",
              "description": "Финансирование проекта по итогам дебатов.",
              "responsible_role_ids": [row["role_id"] for row in funding if row["amount_rub"]], "funding": funding}]
    for lever in levers:
        value = state["levers"][lever["id"]]
        owners = [role_id for role_id, name in state["player_ids"].items() if is_owner(lever["owner"], name)]
        items.append({"item_id": lever["id"], "title": lever["title"], "description": lever["description"],
                      "value": value, "responsible_role_ids": owners, "funding": []})
    total_cost = float(state.get("total_cost") or 0.0)
    ovos = assess_procedural_ovos(state, total_cost)
    return {
        "version": 1,
        "items": items,
        "ovos_status": {
            "ovos_risk": ovos["ovos_risk"],
            "ovos_risk_label": ovos["ovos_risk_label"],
            "health_risk": ovos["health_risk"],
            "health_risk_label": ovos["health_risk_label"],
            "repeat_accident_risk_pct": ovos["repeat_accident_risk_pct"],
            "repeat_accident_label": ovos["repeat_accident_label"],
            "pdk_breach_risk": ovos["pdk_breach_risk"],
            "criteria": ovos["criteria"],
        },
        "warnings": ovos["warnings"],
    }


def votes(raw: dict) -> dict:
    rows = [{"role_id": ROLE_BY_NAME[row["player"]], "vote": VOTES[row["vote"]]}
            for row in raw["voting_summary"]["records"]]
    return {**{value: sum(row["vote"] == value for row in rows) for value in ("for", "against", "abstain")},
            "votes": rows}


def projection(
    raw: dict,
    version: int,
    *,
    basis: str,
    images: bool,
    seed: int | None = None,
    roll_events: bool = True,
    scenario_id: str | None = None,
) -> dict:
    is_final = basis != "proposed_protocol"
    resolved_scenario = scenario_id if scenario_id is not None else raw.get("scenario_id")
    prediction = forecast(
        raw,
        seed=seed,
        roll_events=(roll_events and is_final),
        scenario_id=resolved_scenario,
    )
    outcome = prediction["outcome"]
    payload = {
        "protocol_version": version,
        "basis": basis,
        "period_months": HORIZON_MONTHS,
        "scenario_id": prediction.get("scenario_id"),
        "scenario_title": prediction.get("scenario_title"),
        "outcome_title": outcome["name"],
        "executed_rub": prediction["paid"],
        "commissioning_month": prediction["commissioning_month"],
        "herald_text": prediction["herald_text"],
        "model_version": prediction["model_version"],
        "financial_load": prediction["financial_load"],
        "report_markdown": prediction["report"] if is_final else None,
        "image_url": (f"/api/v1/illustrations/{outcome['id']}.png"
                      if images and illustration(outcome["id"]) else None),
    }
    if is_final:
        payload["ovos_review"] = prediction.get("ovos_review")
        payload["metrics"] = prediction.get("metrics")
        payload["kpis"] = prediction.get("kpis")
        payload["role_fates"] = prediction.get("role_fates")
        payload["public_discussion_protocol"] = prediction.get("public_discussion_protocol")
    return payload
