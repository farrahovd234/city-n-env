"""Deterministic offline checks for majority voting, fault recovery, and consequences model v4."""

import asyncio
from collections import Counter
from copy import deepcopy
from functools import partial
from itertools import product
import json
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx

from consequences_model import forecast
from consequences_model.catalog import MODEL_VERSION, OUTCOMES
from consequences_model.model import simulate
from consequences_model.protocol import Protocol
from negotiation_game import engine
from qa.common import ADMIN, HOLDING, MLN, NGO, REGION, RESIDENTS, ROLES, FastGameClock, assert_player_turn_schema
from test_consequences_model import BUDGETS, EVERY_OUTCOME, WATER_COST, game
from test_majority_voting_api import ALL_FOR, DEFICIT_PLEDGES, FULL_CONDITIONS, FULL_PLEDGES, flexible_answers
from test_web_api import PAUSE, fixture_model, player_turn_reply
from web_backend.app import create_app
from web_backend.results import illustration


TOTAL_COST_RUB = 270 * MLN
TOTAL_COST_KOPECKS = TOTAL_COST_RUB * 100
MAJORITY = (len(ROLES) // 2) + 1
UNANIMOUS = (True,) * len(ROLES)
OUTCOME_ID_BY_NAME = {item["name"]: outcome_id for outcome_id, item in OUTCOMES.items()}
OPEN_RIVER_INDICATORS = (
    "Жители и экологи поддержали протокол на голосовании.",
    "Доверие к администрации восстановлено.",
    "Негатив к холдингу снижен до 60% и ниже.",
    "Рабочие места сохранены.",
)


def _kopecks(amount_rub):
    return round(amount_rub * 100)


def _pledges_for_delta(funding_delta_kopecks: int) -> dict[str, float]:
    return {
        **FULL_PLEDGES,
        HOLDING: FULL_PLEDGES[HOLDING] + funding_delta_kopecks / (100 * MLN),
    }


def _make_provider(
    votes: dict[str, str],
    *,
    pledges: dict[str, float] = FULL_PLEDGES,
    conditions: dict[str, list[dict]] = FULL_CONDITIONS,
    on_vote=None,
    pledge_override=None,
):
    turn = 0

    def provider(request):
        nonlocal turn
        turn += 1
        body = json.loads(request.content)
        role, voting = assert_player_turn_schema(body)
        if voting and on_vote is not None:
            on_vote(role)
        objection = not voting and "ЗАМЕЧАНИЕ К ДОКЛАДУ" in body["messages"][-1]["content"]
        amount = None if objection else pledge_override if (pledge_override is not None and not voting) else pledges[role]
        return player_turn_reply(
            role,
            speech=f"Позиция стороны {role} на шаге {turn} по условиям протокола.",
            voting=voting,
            vote=votes[role],
            contribution=amount,
            conditions=[] if objection else conditions.get(role, []),
        )

    return provider


async def _play_game(answers: dict, provider):
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as model_client:
        with TemporaryDirectory(prefix="city-n-qa-") as directory:
            app = create_app(
                runs_dir=directory,
                embedding_base_url="",
                images=True,
                model_factory=partial(fixture_model, model_client),
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://city.test") as api,
                asyncio.timeout(30),
            ):
                created = await api.post("/api/v1/games", headers={"Idempotency-Key": uuid4().hex})
                path = created.raise_for_status().headers["Location"]
                saved = (await api.put(
                    f"{path}/settings", json={"mode": "manual", "answers": answers}
                )).raise_for_status().json()
                started = await api.post(f"{path}/start", headers={
                    "Idempotency-Key": uuid4().hex,
                    "X-Settings-Revision": str(saved["last_event_id"]),
                })
                started.raise_for_status()
                while True:
                    state = (await api.get(path)).raise_for_status().json()
                    if state["status"] != "running":
                        return state
                    await PAUSE(0.01)


def _check_vote_result(state: dict, expected_votes: dict[str, str], expected_funding_kopecks: int):
    label = {"expected_votes": expected_votes, "expected_funding_kopecks": expected_funding_kopecks}
    assert state["status"] == "completed", (label, state["status"], state.get("error"))
    messages = state["messages"]
    assert len(messages) == 30 and not any(message.get("skipped") for message in messages), (label, messages)

    items = {item["item_id"]: item for item in state["protocol"]["items"]}
    funding = sum(_kopecks(row["amount_rub"]) for row in items["project_funding"]["funding"])
    assert funding == expected_funding_kopecks, (label, funding)

    summary = state["vote_summary"]
    votes = {row["role_id"]: row["vote"] for row in summary["votes"]}
    assert len(summary["votes"]) == len(ROLES) and votes == expected_votes, (label, votes)
    counts = [sum(value == option for value in expected_votes.values()) for option in ("for", "against", "abstain")]
    assert [summary["for"], summary["against"], summary["abstain"]] == counts, (label, summary)

    accepted = summary["for"] >= MAJORITY
    expected_status = "accepted" if accepted else "rejected"
    assert state["protocol_status"] == expected_status, (label, state["protocol_status"])

    result = state["result"]
    assert result["model_version"] == MODEL_VERSION, (label, result["model_version"])
    expected_basis = "accepted_protocol" if accepted else "no_agreement"
    assert result["basis"] == expected_basis, (label, result["basis"])
    if not accepted:
        assert _kopecks(result["executed_rub"]) == 0 and result["commissioning_month"] is None, (label, result)
    outcome_id = OUTCOME_ID_BY_NAME[result["outcome_title"]]
    assert result["image_url"] == f"/api/v1/illustrations/{outcome_id}.png", (label, result["image_url"], outcome_id)
    assert result["herald_text"].strip(), (label, "Пустой текст газеты")
    return {
        "funding_kopecks": funding,
        "votes_for": summary["for"],
        "votes_abstain": summary["abstain"],
        "protocol_status": expected_status,
        "outcome": outcome_id,
        "executed_rub": result["executed_rub"],
        "commissioning_month": result["commissioning_month"],
    }


async def _vote_mask_case(mask: tuple[bool, ...], funding_delta: int):
    votes = {role: "for" if supports else "against" for role, supports in zip(ROLES, mask, strict=True)}
    llm_voters = []
    state = await _play_game(
        flexible_answers(),
        _make_provider(votes, pledges=_pledges_for_delta(funding_delta), on_vote=llm_voters.append),
    )
    assert llm_voters == list(ROLES), (votes, funding_delta, llm_voters)
    return _check_vote_result(state, votes, TOTAL_COST_KOPECKS + funding_delta)


async def _voting_checks():
    masks = list(product((False, True), repeat=len(ROLES)))
    cases = [(mask, 0) for mask in masks] + [(UNANIMOUS, -1), (UNANIMOUS, 1)]
    results = []
    for offset in range(0, len(cases), 4):
        async with asyncio.TaskGroup() as tasks:
            batch = [tasks.create_task(_vote_mask_case(*case)) for case in cases[offset:offset + 4]]
        results.extend(task.result() for task in batch)

    mask_statuses = Counter(result["protocol_status"] for result in results[:len(masks)])
    assert mask_statuses == {"accepted": 16, "rejected": 16}, mask_statuses
    exact_budget, one_kopeck_short, one_kopeck_over = results[-3:]
    assert one_kopeck_short["protocol_status"] == "accepted", one_kopeck_short
    assert one_kopeck_over["protocol_status"] == "accepted", one_kopeck_over

    # Majority (3 for + 1 abstain + 1 against) accepts protocol even with a 50M deficit.
    deficit_votes = {ADMIN: "abstain", HOLDING: "for", REGION: "for", RESIDENTS: "for", NGO: "against"}
    deficit_voters = []
    deficit_state = await _play_game(
        flexible_answers(),
        _make_provider(deficit_votes, pledges=DEFICIT_PLEDGES, on_vote=deficit_voters.append),
    )
    assert deficit_voters == list(ROLES), deficit_voters
    deficit_evidence = _check_vote_result(deficit_state, deficit_votes, 220 * MLN * 100)
    assert deficit_evidence["outcome"] == "dolgostroy", deficit_evidence
    assert deficit_evidence["executed_rub"] == 215 * MLN, deficit_evidence
    assert deficit_evidence["commissioning_month"] == 60, deficit_evidence

    # Minority with abstentions (2 for + 2 abstain + 1 against) rejects even at full budget.
    minority_votes = {ADMIN: "for", HOLDING: "for", REGION: "abstain", RESIDENTS: "abstain", NGO: "against"}
    minority_state = await _play_game(flexible_answers(), _make_provider(minority_votes))
    minority_evidence = _check_vote_result(minority_state, minority_votes, TOTAL_COST_KOPECKS)
    assert minority_evidence["protocol_status"] == "rejected", minority_evidence

    # Forced against triggers strictly for a role whose own red line is violated, never for budget deficit.
    red_line_answers = flexible_answers()
    red_line_answers[NGO]["open_sensors"] = False
    red_line_conditions = {**FULL_CONDITIONS, NGO: [{"lever_id": "open_sensors", "value_json": "false"}]}
    red_line_voters = []
    red_line_state = await _play_game(
        red_line_answers,
        _make_provider(ALL_FOR, pledges=DEFICIT_PLEDGES, conditions=red_line_conditions, on_vote=red_line_voters.append),
    )
    assert red_line_voters == [ADMIN, HOLDING, REGION, NGO], red_line_voters
    red_line_evidence = _check_vote_result(red_line_state, {**ALL_FOR, RESIDENTS: "against"}, 220 * MLN * 100)
    assert red_line_evidence["protocol_status"] == "accepted", red_line_evidence

    # Verify all 8 consequences v4 outcomes are reachable through the HTTP API.
    eight_cases = (
        ("open_river", FULL_PLEDGES, ALL_FOR),
        ("closed_data", FULL_PLEDGES, {**ALL_FOR, NGO: "abstain"}),
        ("compromise", FULL_PLEDGES, {**ALL_FOR, RESIDENTS: "abstain"}),
        ("dolgostroy", DEFICIT_PLEDGES, ALL_FOR),
        ("nedostroy", FULL_PLEDGES, {**ALL_FOR, HOLDING: "against"}),
        ("without_residents", FULL_PLEDGES, {**ALL_FOR, RESIDENTS: "against", NGO: "abstain"}),
        ("each_for_self", FULL_PLEDGES, {ADMIN: "for", HOLDING: "for", REGION: "against", RESIDENTS: "against", NGO: "against"}),
        ("stagnation", FULL_PLEDGES, {ADMIN: "against", HOLDING: "against", REGION: "for", RESIDENTS: "for", NGO: "abstain"}),
    )
    api_outcomes = {}
    for expected_outcome, pledges, votes in eight_cases:
        state = await _play_game(flexible_answers(), _make_provider(votes, pledges=pledges))
        expected_funding = sum(_kopecks(amount * MLN) for amount in pledges.values())
        evidence = _check_vote_result(state, votes, expected_funding)
        assert evidence["outcome"] == expected_outcome, (expected_outcome, evidence)
        if expected_outcome == "open_river":
            herald = state["result"]["herald_text"]
            for line in OPEN_RIVER_INDICATORS:
                assert line in herald, (line, herald)
        api_outcomes[expected_outcome] = evidence
    assert api_outcomes.keys() == OUTCOMES.keys(), api_outcomes.keys()

    return {
        "api_games": len(results) + 3 + len(eight_cases),
        "vote_masks": len(masks),
        "mask_statuses": dict(mask_statuses),
        "majority_funding_checks": {
            "exact_budget": exact_budget,
            "one_kopeck_short": one_kopeck_short,
            "one_kopeck_over": one_kopeck_over,
        },
        "deficit_with_abstain": deficit_evidence,
        "minority_with_abstain": minority_evidence,
        "red_line_forced_against": {"llm_voters": red_line_voters, **red_line_evidence},
    }, api_outcomes


async def _fault_check():
    faults = iter(("http_503", "invalid_pledge", "invalid_pledge"))
    injected = []
    affected_requests = []
    normal = _make_provider(ALL_FOR)
    invalid = _make_provider(ALL_FOR, pledge_override=999)

    def provider(request):
        fault = next(faults, None)
        if fault:
            injected.append(fault)
            affected_requests.append(json.loads(request.content))
        if fault == "http_503":
            return httpx.Response(503, json={"error": {"message": "Temporary QA provider error"}})
        if fault == "invalid_pledge":
            return invalid(request)
        return normal(request)

    state = await _play_game(flexible_answers(), provider)
    evidence = _check_vote_result(state, ALL_FOR, TOTAL_COST_KOPECKS)
    assert injected == ["http_503", "invalid_pledge", "invalid_pledge"], injected
    first, retry, repair = affected_requests
    assert first == retry and retry["model"] == repair["model"], "Ошибки провайдера должны повторять тот же ход"
    assert len(repair["messages"]) == len(retry["messages"]) + 1, "Невалидный взнос должен запускать повтор с исправлением"
    return {**evidence, "injected": dict(Counter(injected)), "messages": len(state["messages"])}


def _consequence_checks():
    bool_fields = ("tariffs_freeze", "tax_relief", "open_sensors", "protest_moratorium", "water_supply")
    splits = (
        {ADMIN: 10 * MLN, HOLDING: 100 * MLN, REGION: 60 * MLN},          # 170M — тяжёлый дефицит (Недострой)
        {ADMIN: 10 * MLN, HOLDING: 120 * MLN, REGION: 90 * MLN},          # 220M — умеренный дефицит (Долгострой)
        {ADMIN: 10 * MLN, HOLDING: 170 * MLN, REGION: 90 * MLN - 0.01},   # 270M - 1 коп.
        {ADMIN: 10 * MLN, HOLDING: 170 * MLN, REGION: 90 * MLN},          # 270M — ровно смета
        {ADMIN: 10 * MLN, HOLDING: 175 * MLN, REGION: 90 * MLN},          # 275M — профицит
    )
    funding_cases = [(split, sum(_kopecks(value) for value in split.values())) for split in splits]
    vote_masks = list(product((False, True), repeat=len(ROLES)))
    timelines = (24, 25, 36, 48)
    cases = product(
        product((False, True), repeat=len(bool_fields)),
        ("70%", "100%"),
        ("city", "shared", "holding"),
        timelines,
        funding_cases,
    )
    reached = Counter()
    accepted_count = 0
    unique_protocols = 0
    for switches, mode, guilt, months, (contributions, _funds) in cases:
        conditions = {
            **dict(zip(bool_fields, switches, strict=True)),
            "plant_mode": mode,
            "guilt": guilt,
            "timeline": months,
        }
        spending = {ADMIN: WATER_COST} if conditions["water_supply"] else {}
        for mask in vote_masks:
            accepted = sum(mask) >= MAJORITY
            protocol = Protocol(
                TOTAL_COST_RUB,
                contributions,
                conditions,
                dict(zip(ROLES, mask, strict=True)),
                accepted,
                BUDGETS,
                spending,
            )
            result = simulate(protocol)
            facts = result["facts"]
            if not accepted:
                assert _kopecks(facts["paid"]) == 0 and facts["month"] is None, (protocol, facts)
            reached[result["outcome"]["id"]] += 1
            accepted_count += int(accepted)
            unique_protocols += 1

    assert reached.keys() == OUTCOMES.keys(), reached
    model_outcomes = {forecast(example)["outcome"]["id"] for example in EVERY_OUTCOME.values()}
    assert model_outcomes == OUTCOMES.keys(), model_outcomes
    for outcome in model_outcomes:
        assert illustration(outcome), f"Missing illustration for {outcome}"

    open_river = forecast(deepcopy(EVERY_OUTCOME["Открытая река"]))
    for line in OPEN_RIVER_INDICATORS:
        assert line in open_river["herald_text"], (line, open_river["herald_text"])

    city_liability = forecast(game(splits[3], dict.fromkeys(ROLES, True), {
        "open_sensors": True, "water_supply": True, "tariffs_freeze": True, "guilt": "city",
    }))
    politics = city_liability["state"]["year_10"]["subsystems"]["politics"]
    newspaper_line = "Доверие к администрации восстановлено частично"
    assert politics == "частично" and newspaper_line in city_liability["herald_text"], city_liability["herald_text"]

    return {
        "model_version": MODEL_VERSION,
        "projection_cases": reached.total(),
        "unique_protocols_simulated": unique_protocols,
        "accepted": accepted_count,
        "outcomes": dict(sorted(reached.items())),
        "model_outcomes": sorted(model_outcomes),
        "model_fixture_cases": len(EVERY_OUTCOME),
        "funding_samples_kopecks": [funds for _, funds in funding_cases],
        "timeline_samples_months": list(timelines),
        "open_river_indicators_verified": len(OPEN_RIVER_INDICATORS),
        "newspaper_politics": {"model_value": politics, "verified_text": newspaper_line},
    }


async def run_rule_checks():
    """Check majority voting, fault recovery, and the consequences model v4 matrix."""
    with patch.object(engine, "asyncio", FastGameClock()):
        voting, api_outcomes = await _voting_checks()
        recovery = await _fault_check()
    consequences = {**_consequence_checks(), "api_outcomes": sorted(api_outcomes)}
    return {"voting": voting, "provider_recovery": recovery, "consequences": consequences}
