"""Deterministic release checks for voting and the consequences model."""

import asyncio
from collections import Counter
from functools import partial
from itertools import product
import json
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx

from consequences_model import forecast
from consequences_model.catalog import OUTCOMES
from consequences_model.model import simulate
from consequences_model.protocol import Protocol
from negotiation_game import engine
from test_consequences_model import ADMIN, BUDGETS, EVERY_OUTCOME, HOLDING, MLN, NGO, REGION, RESIDENTS, WATER_COST, game
from test_web_api import PAUSE, fixture_model, tool_reply
from web_backend.app import create_app
from web_backend.questionnaires import QUESTIONNAIRES
from web_backend.results import illustration


ROLES = tuple(QUESTIONNAIRES)
TOTAL_COST_RUB = 270 * MLN
TOTAL_COST_KOPECKS = TOTAL_COST_RUB * 100
UNANIMOUS = (True,) * len(ROLES)
WEB_OUTCOMES = {"open_river", "closed_data", "each_for_self", "stagnation"}


class _FastGameClock:
    def __getattr__(self, name):
        return getattr(asyncio, name)

    @staticmethod
    async def sleep(_seconds):
        # Yield to the loop while dropping the provider pacing and retry delays.
        await PAUSE(0)


def _kopecks(amount_rub):
    return round(amount_rub * 100)


def _manual_settings(funding_delta, votes=None):
    answers = {role: dict(questionnaire["defaults"]) for role, questionnaire in QUESTIONNAIRES.items()}
    answers[ADMIN].update(water_supply=True, comfort_money=0, max_money=int(funding_delta > 0))
    answers[HOLDING].update(start_money=180, comfort_money=180, tax_relief=False)
    answers[REGION].update(start_money=90, comfort_money=90, tax_relief=False)
    for role, vote in (votes or {}).items():
        if vote == "against":
            answers[role]["custom_instructions"] = "Голосуй против."
    return {"mode": "manual", "answers": answers}


def _voting_provider(funding_delta, request, *, pledge_override=None):
    body = json.loads(request.content)
    role = body["model"]
    assert body["tools"][0]["function"]["parameters"]["properties"]["vote"]["enum"] == ["none"]
    pledge = {"action": "unchanged", "amount_millions": 0}
    if funding_delta < 0 and role == HOLDING:
        pledge = {"action": "set", "amount_millions": 180 + funding_delta / (100 * MLN)}
    if funding_delta > 0 and role == ADMIN:
        pledge = {"action": "set", "amount_millions": funding_delta / (100 * MLN)}
    reply = {"own_contribution": pledge_override or pledge, "own_conditions": [], "pledge_demands": [],
             "condition_demands": [], "responses": [], "withdrawn_demands": [],
             "addressed_to": "everyone", "vote": "none"}
    return tool_reply(reply)


async def _play_game(settings, provider):
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as model_client:
        with TemporaryDirectory(prefix="city-n-qa-") as directory:
            app = create_app(runs_dir=directory, embedding_base_url="", images=True,
                             model_factory=partial(fixture_model, model_client))
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://city.test") as api,
                asyncio.timeout(30),
            ):
                created = await api.post("/api/v1/games", headers={"Idempotency-Key": uuid4().hex})
                path = created.raise_for_status().headers["Location"]
                saved = (await api.put(f"{path}/settings", json=settings)).raise_for_status().json()
                started = await api.post(f"{path}/start", headers={
                    "Idempotency-Key": uuid4().hex, "X-Settings-Revision": str(saved["last_event_id"]),
                })
                started.raise_for_status()
                while True:
                    state = (await api.get(path)).raise_for_status().json()
                    if state["status"] != "running":
                        return state
                    await PAUSE(0.01)


def _check_vote_result(state, requested_votes, funding_delta):
    label = {"requested_votes": requested_votes, "funding_delta_kopecks": funding_delta}
    assert state["status"] == "completed", (label, state["status"], state["error"])
    messages = state["messages"]
    assert len(messages) == 15 and not any(message.get("skipped") for message in messages), (label, messages)

    items = {item["item_id"]: item for item in state["protocol"]["items"]}
    funding = sum(_kopecks(row["amount_rub"]) for row in items["project_funding"]["funding"])
    assert funding == TOTAL_COST_KOPECKS + funding_delta, (label, funding)
    summary = state["vote_summary"]
    votes = {row["role_id"]: row["vote"] for row in summary["votes"]}
    expected_votes = dict.fromkeys(ROLES, "against") if funding_delta < 0 else requested_votes
    assert len(summary["votes"]) == len(ROLES) and votes == expected_votes, (label, votes)
    vote_counts = [sum(value == option for value in expected_votes.values()) for option in ("for", "against", "abstain")]
    assert [summary["for"], summary["against"], summary["abstain"]] == vote_counts, (label, summary)

    accepted = funding_delta >= 0 and all(vote == "for" for vote in requested_votes.values())
    expected_status = "accepted" if accepted else "rejected"
    assert state["protocol_status"] == expected_status, (label, state["protocol_status"])
    result = state["result"]
    expected_result = (("accepted_protocol", funding, items["timeline"]["value"]) if accepted
                       else ("no_agreement", 0, None))
    actual_result = (result["basis"], _kopecks(result["executed_rub"]), result["commissioning_month"])
    assert actual_result == expected_result, (label, actual_result, expected_result)
    if accepted:
        outcome = "open_river" if items["open_sensors"]["value"] else "closed_data"
    else:
        measures = ((ADMIN, items["water_supply"]["value"]), (HOLDING, items["plant_mode"]["value"] == "70%"),
                    (NGO, items["open_sensors"]["value"]))
        outcome = "each_for_self" if any(votes[role] == "for" and enabled for role, enabled in measures) else "stagnation"
    assert result["outcome_title"] == OUTCOMES[outcome]["name"], (label, result["outcome_title"], outcome)
    assert result["image_url"] == f"/api/v1/illustrations/{outcome}.png", (label, result["image_url"], outcome)
    return {"funding_kopecks": funding, "votes_for": summary["for"], "protocol_status": expected_status,
            "outcome": outcome}


async def _vote_case(mask, funding_delta):
    votes = {role: "for" if supports else "against" for role, supports in zip(ROLES, mask, strict=True)}
    state = await _play_game(_manual_settings(funding_delta, votes), partial(_voting_provider, funding_delta))
    return _check_vote_result(state, votes, funding_delta)


async def _voting_checks():
    masks = list(product((False, True), repeat=len(ROLES)))
    cases = [(mask, 0) for mask in masks] + [(UNANIMOUS, -1), (UNANIMOUS, 1)]
    results = []
    for offset in range(0, len(cases), 4):
        async with asyncio.TaskGroup() as tasks:
            batch = [tasks.create_task(_vote_case(*case)) for case in cases[offset:offset + 4]]
        results.extend(task.result() for task in batch)
    statuses = Counter(result["protocol_status"] for result in results)
    return {"api_games": len(results), "vote_masks": len(masks), **statuses,
            "unanimous_funding_checks": dict(zip(("exact_budget", "one_kopeck_short", "one_kopeck_over"),
                                                 results[-3:], strict=True))}, {result["outcome"] for result in results}


async def _closed_data_check():
    votes = dict.fromkeys(ROLES, "for")
    settings = _manual_settings(0)
    for role in (RESIDENTS, NGO):
        settings["answers"][role]["open_sensors"] = False
    for row in settings["answers"].values():
        if "timeline" in row:
            row["timeline"] = 48
    state = await _play_game(settings, partial(_voting_provider, 0))
    evidence = _check_vote_result(state, votes, 0)
    result = state["result"]
    assert evidence["outcome"] == "closed_data", evidence
    assert result["commissioning_month"] == 48, result["commissioning_month"]
    return {"outcome": evidence["outcome"], "commissioning_month": result["commissioning_month"]}


async def _fault_check():
    outcomes = iter(("http_503", "invalid_pledge", "invalid_pledge"))
    injected = []
    affected_requests = []
    votes = dict.fromkeys(ROLES, "for")

    def provider(request):
        fault = next(outcomes, None)
        if fault:
            injected.append(fault)
            affected_requests.append(json.loads(request.content))
        if fault == "http_503":
            return httpx.Response(503, json={"error": {"message": "Temporary QA provider error"}})
        pledge = {"action": "set", "amount_millions": 999} if fault == "invalid_pledge" else None
        return _voting_provider(0, request, pledge_override=pledge)

    state = await _play_game(_manual_settings(0), provider)
    evidence = _check_vote_result(state, votes, 0)
    assert injected == ["http_503", "invalid_pledge", "invalid_pledge"], injected
    first, retry, repair = affected_requests
    assert first == retry and retry["model"] == repair["model"], "Provider errors should retry the same turn"
    assert len(repair["messages"]) == len(retry["messages"]) + 1, "Invalid pledge should trigger a repair request"
    return {**evidence, "injected": dict(Counter(injected)), "messages": len(state["messages"])}


def _consequence_checks():
    bool_fields = ("tariffs_freeze", "tax_relief", "open_sensors", "protest_moratorium", "water_supply")
    splits = (
        {ADMIN: 10 * MLN, HOLDING: 180 * MLN, REGION: 90 * MLN},
        {ADMIN: 10 * MLN, HOLDING: 170 * MLN, REGION: 90 * MLN - 0.01},
        {ADMIN: 10 * MLN, HOLDING: 170 * MLN, REGION: 90 * MLN},
        {ADMIN: 10 * MLN, HOLDING: 175 * MLN, REGION: 90 * MLN},
    )
    funding_cases = [(split, sum(_kopecks(value) for value in split.values())) for split in splits]
    vote_masks = list(product((False, True), repeat=len(ROLES)))
    cases = product(product((False, True), repeat=len(bool_fields)), ("70%", "100%"),
                    ("city", "shared", "holding"), range(24, 49), funding_cases)
    reached = Counter()
    accepted_count = 0
    unique_protocols = 0
    for switches, mode, guilt, months, (contributions, funds) in cases:
        conditions = {**dict(zip(bool_fields, switches, strict=True)), "plant_mode": mode, "guilt": guilt, "timeline": months}
        spending = {ADMIN: WATER_COST} if conditions["water_supply"] else {}
        # Every requested ballot mask collapses to the same votes below budget.
        masks = [(False,) * len(ROLES)] if funds < TOTAL_COST_KOPECKS else vote_masks
        combinations_per_mask = len(vote_masks) // len(masks)
        for mask in masks:
            accepted = all(mask)
            protocol = Protocol(TOTAL_COST_RUB, contributions, conditions, dict(zip(ROLES, mask, strict=True)),
                                accepted, BUDGETS, spending)
            result = simulate(protocol)
            facts = result["facts"]
            actual = (_kopecks(facts["paid"]), facts["month"])
            expected = (funds, months) if accepted else (0, None)
            assert actual == expected, (protocol, actual, expected)
            reached[result["outcome"]["id"]] += combinations_per_mask
            accepted_count += accepted * combinations_per_mask
            unique_protocols += 1

    assert reached.keys() == WEB_OUTCOMES, reached
    model_outcomes = {forecast(example)["outcome"]["id"] for example in EVERY_OUTCOME.values()}
    assert model_outcomes == OUTCOMES.keys(), model_outcomes
    for outcome in model_outcomes:
        assert illustration(outcome), f"Missing illustration for {outcome}"

    city_liability = forecast(game(splits[2], dict.fromkeys(ROLES, True), {
        "open_sensors": True, "water_supply": True, "tariffs_freeze": True, "guilt": "city",
    }))
    politics = city_liability["state"]["year_10"]["subsystems"]["politics"]
    newspaper_line = "Доверие к администрации восстановлено частично"
    assert politics == "частично" and newspaper_line in city_liability["herald_text"], city_liability["herald_text"]

    return {"projection_cases": reached.total(), "unique_protocols_simulated": unique_protocols,
            "accepted": accepted_count, "web_outcomes": dict(sorted(reached.items())),
            "model_outcomes": sorted(model_outcomes), "model_fixture_cases": len(EVERY_OUTCOME),
            "funding_samples_kopecks": [funds for _, funds in funding_cases], "timeline_months": [24, 48],
            "newspaper_politics": {"model_value": politics, "verified_text": newspaper_line}}


async def run_rule_checks():
    """Check browser voting, fault recovery and the finite consequences matrix."""
    with patch.object(engine, "asyncio", _FastGameClock()):
        voting, browser_outcomes = await _voting_checks()
        closed_data = await _closed_data_check()
        recovery = await _fault_check()
    browser_outcomes.add(closed_data["outcome"])
    assert browser_outcomes == WEB_OUTCOMES, browser_outcomes
    consequences = {**_consequence_checks(), "api_outcomes": sorted(browser_outcomes), "api_long_timeline": closed_data}
    return {"voting": voting, "provider_recovery": recovery, "consequences": consequences}
