"""Offline Playwright browser QA checks against the local app with a mocked LLM."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
import json
import os
import re
import shutil
import socket
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from playwright.async_api import Error, async_playwright, expect
import uvicorn

from negotiation_game import engine
from qa.common import (
    ADMIN,
    HOLDING,
    NGO,
    REGION,
    RESIDENTS,
    FastGameClock,
    assert_player_turn_schema,
    tool_reply_for,
)
from test_majority_voting_api import ALL_FOR, DEFICIT_PLEDGES, FULL_CONDITIONS, FULL_PLEDGES, flexible_answers
from test_session_storage import fail_writes_when
from test_web_api import fixture_model, player_turn_reply
from web_backend.app import create_app


GAMES = "/api/v1/games"
OBSERVATION = "Сторона ясно обозначила свою позицию и связала её с условиями протокола."


@dataclass(frozen=True)
class OutcomeCase:
    outcome_id: str
    title: str
    protocol_status: str
    pledges: dict[str, float]
    votes: dict[str, str]


OUTCOME_CASES = (
    OutcomeCase("open_river", "Открытая река", "accepted", FULL_PLEDGES, ALL_FOR),
    OutcomeCase(
        "dolgostroy",
        "Долгострой",
        "accepted",
        DEFICIT_PLEDGES,
        {ADMIN: "abstain", HOLDING: "for", REGION: "for", RESIDENTS: "for", NGO: "against"},
    ),
    OutcomeCase(
        "without_residents",
        "Решили без жителей",
        "accepted",
        FULL_PLEDGES,
        {**ALL_FOR, RESIDENTS: "against", NGO: "abstain"},
    ),
    OutcomeCase(
        "each_for_self",
        "Каждый сам за себя",
        "rejected",
        FULL_PLEDGES,
        {ADMIN: "for", HOLDING: "for", REGION: "against", RESIDENTS: "against", NGO: "against"},
    ),
)


@dataclass
class MockProviderState:
    pledges: dict[str, float] = field(default_factory=lambda: dict(FULL_PLEDGES))
    votes: dict[str, str] = field(default_factory=lambda: dict(ALL_FOR))
    turn: int = 0

    def configure(self, *, pledges=FULL_PLEDGES, votes=ALL_FOR):
        self.pledges = dict(pledges)
        self.votes = dict(votes)

    def __call__(self, request):
        body = json.loads(request.content)
        tools = body.get("tools") or []
        assert len(tools) == 1, tools
        name = tools[0]["function"]["name"]
        if name in {"AnalysisDraft", "MoveDraft"}:
            target = json.loads(body["messages"][-1]["content"])["target_move_id"]
            return tool_reply_for(name, {"move_id": target, "observation": OBSERVATION, "verdict": "keep"})

        role, voting = assert_player_turn_schema(body)
        self.turn += 1
        objection = not voting and "ЗАМЕЧАНИЕ К ДОКЛАДУ" in body["messages"][-1]["content"]
        return player_turn_reply(
            role,
            speech=f"Реплика {role} на ходе {self.turn} по условиям протокола.",
            voting=voting,
            vote=self.votes[role],
            contribution=None if objection else self.pledges[role],
            conditions=[] if objection else FULL_CONDITIONS.get(role, []),
        )


@asynccontextmanager
async def local_server():
    provider_state = MockProviderState()
    with (
        TemporaryDirectory(prefix="city-n-browser-") as runs,
        socket.socket() as listener,
        patch.object(engine, "asyncio", FastGameClock()),
        patch.dict(os.environ, {"CITY_N_SECURE_COOKIE": "0"}),
    ):
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider_state)) as provider:
            app = create_app(
                runs_dir=runs,
                model_factory=partial(fixture_model, provider),
                images=True,
                embedding_base_url="",
            )
            server = uvicorn.Server(uvicorn.Config(
                app, log_level="warning", lifespan="on", access_log=False, timeout_graceful_shutdown=5,
            ))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(15):
                    while not server.started:
                        if serving.done():
                            await serving
                            raise RuntimeError("Сервер браузерной проверки завершился при запуске.")
                        await asyncio.sleep(0.01)
                yield f"http://127.0.0.1:{port}", provider_state
            finally:
                server.should_exit = True
                await serving


async def launch_chromium(playwright):
    executable = os.getenv("CITY_N_QA_CHROMIUM")
    if executable:
        return await playwright.chromium.launch(executable_path=executable)
    try:
        return await playwright.chromium.launch()
    except Error as error:
        if "Executable doesn't exist" not in str(error):
            raise
        system = shutil.which("chromium") or shutil.which("chromium-browser")
        if not system:
            raise
        return await playwright.chromium.launch(executable_path=system)


async def open_draft(page):
    await page.goto("/")
    async with page.expect_response(
        lambda response: response.url.endswith(GAMES) and response.request.method == "POST"
    ) as created:
        await page.locator("#start-link").click()
    response = await created.value
    assert response.status == 201, await response.text()
    draft = await response.json()
    await expect(page.locator("#roles-nav li").first).to_have_attribute("data-game", draft["game_id"])
    return draft, f"{GAMES}/{draft['game_id']}"


async def snapshot(page, path):
    response = await page.request.get(path)
    assert response.ok, await response.text()
    return await response.json()


def answers_by_role(game):
    return {role["role_id"]: role["answers"] for role in game["settings"]["roles"]}


async def autofill(page, roles):
    for role in roles:
        await page.locator(f'#roles-nav .role-link[data-role-id="{role}"]').click()
        await page.locator(f'[data-auto-role="{role}"]').click()


async def fill_answers(page, forms, answers_map):
    for role, form in forms.items():
        await page.locator(f'#roles-nav .role-link[data-role-id="{role}"]').click()
        answers = answers_map[role]
        for field in form["fields"]:
            key = field["id"]
            value = answers[key]
            if field.get("number_range"):
                await page.locator(f"#question-{key}").fill(str(value))
            elif field["options"]:
                index = next(
                    idx for idx, option in enumerate(field["options"])
                    if type(option["value"]) is type(value) and option["value"] == value
                )
                await page.locator(f"#question-{role}-{key}-{index}").locator("..").click()
            elif value:
                await page.locator(f"#question-{key}").fill(value)


async def check_local_autofill_and_clean_ui(context, _provider_state):
    page = await context.new_page()
    draft, path = await open_draft(page)
    settings_url = f"{path}/settings"
    put_requests = []
    page.on("request", lambda req: put_requests.append(req.method) if req.url.endswith(settings_url) else None)

    # Confirm deleted instruction preview modal and legacy manual/roles forms are absent.
    await expect(page.get_by_role("dialog", name="Как игра поняла инструкции")).to_have_count(0)
    for removed in (
        "#instruction-preview-dialog",
        "#instruction-preview-roles",
        "#manual-input",
        "#instruction-form",
        "#instruction-role",
        "#instruction-text",
        "#settings-conflicts-dialog",
    ):
        await expect(page.locator(removed)).to_have_count(0)

    # Configure custom values on industrial_holding, then autofill ONLY city_administration.
    await autofill(page, [HOLDING])
    await page.locator("#question-comfort_money").fill("135")
    custom_note = "Сохранять рабочие места и прозрачный график реконструкции."
    await page.locator("#question-custom_instructions").fill(custom_note)
    await expect(page.locator("#settings-progress")).to_have_text("Анкеты: 1 / 5")

    await autofill(page, [ADMIN])
    await expect(page.locator("#settings-progress")).to_have_text("Анкеты: 2 / 5")
    assert not put_requests, f"Локальная автонастройка отправила запрос на сервер: {put_requests}"
    assert (await snapshot(page, path))["last_event_id"] == 0

    # Other roles were NOT overwritten, and values persist across reload.
    await page.locator(f'#roles-nav .role-link[data-role-id="{HOLDING}"]').click()
    await expect(page.locator("#question-comfort_money")).to_have_value("135")
    await expect(page.locator("#question-custom_instructions")).to_have_value(custom_note)
    await page.reload()
    await expect(page.locator("#settings-progress")).to_have_text("Анкеты: 2 / 5")
    await expect(page.locator("#question-comfort_money")).to_have_value("135")
    assert not put_requests, put_requests

    # Re-triggering autofill on an already filled role asks confirmation and resets ONLY that role.
    await page.locator(f'#roles-nav .role-link[data-role-id="{ADMIN}"]').click()
    await page.locator("#question-comfort_money").fill("15")
    await page.locator(f'#roles-nav .role-link[data-role-id="{HOLDING}"]').click()
    dialog = page.locator("#auto-settings-dialog")
    await page.locator(f'[data-auto-role="{HOLDING}"]').click()
    await expect(dialog).to_be_visible()
    await dialog.locator('[value="cancel"]').click()
    await expect(dialog).to_be_hidden()
    await expect(page.locator("#question-comfort_money")).to_have_value("135")

    await page.locator(f'[data-auto-role="{HOLDING}"]').click()
    await expect(dialog).to_be_visible()
    await dialog.locator('[value="confirm"]').click()
    await expect(dialog).to_be_hidden()
    holding_default = str(draft["scenario"]["questionnaires"][HOLDING]["defaults"]["comfort_money"])
    await expect(page.locator("#question-comfort_money")).to_have_value(holding_default)
    await page.locator(f'#roles-nav .role-link[data-role-id="{ADMIN}"]').click()
    await expect(page.locator("#question-comfort_money")).to_have_value("15")
    assert not put_requests, put_requests
    return {"single_role_autofill_isolated": True, "no_server_put": True, "legacy_ui_absent": True}


async def check_draft_recovery_and_direct_start(context, provider_state):
    provider_state.configure(pledges=FULL_PLEDGES, votes=ALL_FOR)
    page = await context.new_page()
    draft, path = await open_draft(page)
    roles = draft["scenario"]["role_order"]
    progress = page.locator("#settings-progress")

    await autofill(page, roles[:1])
    await page.reload()
    await expect(progress).to_have_text("Анкеты: 1 / 5")
    await expect(page.locator("#roles-nav li").first).to_have_attribute("data-game", draft["game_id"])
    await autofill(page, roles[1:])
    await expect(progress).to_have_text("Анкеты: 5 / 5")
    assert (await snapshot(page, path))["last_event_id"] == 0

    # Add custom instruction and verify direct start WITHOUT any preview modal.
    await page.locator(f'#roles-nav .role-link[data-role-id="{ADMIN}"]').click()
    instruction = "Подчёркивай важность стабильного водоснабжения для горожан."
    await page.locator("#question-custom_instructions").fill(instruction)

    async def expire_cursor(route):
        endpoint = route.request.url.split("?", 1)[0]
        await route.continue_(url=f"{endpoint}?after=2147483647")

    events = re.compile(re.escape(path) + r"/events\?after=")
    await page.route(events, expire_cursor)
    async with page.expect_response(lambda response: events.search(response.url) and response.status == 409) as expired:
        await page.locator("#submit-settings-btn").click()
    response = await expired.value
    assert (await response.json())["code"] == "EVENT_CURSOR_EXPIRED"

    reveal = page.locator("#debate-open-final")
    await expect(reveal).to_be_visible()
    game = await snapshot(page, path)
    assert game["status"] == "completed", game["status"]
    assert game["settings"]["setup_mode"] == "manual", game["settings"]["setup_mode"]
    assert answers_by_role(game)[ADMIN]["custom_instructions"] == instruction
    messages = game["messages"]
    assert len(messages) == len({msg["message_id"] for msg in messages}) == draft["scenario"]["max_dialogue_messages"]
    speeches = page.locator("#debate-feed .speech-item")
    speech_roles = "nodes => nodes.map(node => node.dataset.roleId)"
    expected_roles = [msg["role_id"] for msg in messages]
    assert await speeches.evaluate_all(speech_roles) == expected_roles
    assert await page.locator("#debate-feed .journal-round").count() == 10

    await page.reload()
    await expect(reveal).to_be_visible()
    assert await speeches.evaluate_all(speech_roles) == expected_roles
    await reveal.click()
    await page.reload()
    await expect(page.locator("#final-text-content p").first).to_be_visible()
    return {
        "direct_start_with_custom_instruction": True,
        "draft_reloaded": True,
        "cursor_recovered": True,
        "completed_reloaded": True,
        "speeches": len(messages),
    }


async def check_competing_starts(context, provider_state):
    provider_state.configure(pledges=FULL_PLEDGES, votes=ALL_FOR)
    tab_a, tab_b = await context.new_page(), await context.new_page()
    draft, path = await open_draft(tab_a)
    await tab_b.goto("/#settings")
    await expect(tab_b.locator("#roles-nav li").first).to_have_attribute("data-game", draft["game_id"])
    roles = draft["scenario"]["role_order"]
    start_url = f"{path}/start"
    waiting_a, waiting_b = asyncio.Event(), asyncio.Event()
    release_a, release_b = asyncio.Event(), asyncio.Event()

    def hold_start(waiting, release):
        async def hold(route):
            waiting.set()
            await release.wait()
            await route.continue_()

        return hold

    for page, amount, waiting, release in ((tab_a, "121", waiting_a, release_a),
                                           (tab_b, "122", waiting_b, release_b)):
        await autofill(page, roles)
        await page.locator(f'#roles-nav .role-link[data-role-id="{HOLDING}"]').click()
        await page.locator("#question-comfort_money").fill(amount)
        await page.route(start_url, hold_start(waiting, release))

    try:
        await tab_a.locator("#submit-settings-btn").click()
        await asyncio.wait_for(waiting_a.wait(), 10)
        saved_a = await snapshot(tab_a, path)
        assert answers_by_role(saved_a)[HOLDING]["comfort_money"] == 121
        await tab_b.locator("#submit-settings-btn").click()
        await asyncio.wait_for(waiting_b.wait(), 10)
        saved_b = await snapshot(tab_b, path)
        assert answers_by_role(saved_b)[HOLDING]["comfort_money"] == 122

        release_b.set()
        await expect(tab_b.locator("#debate-open-final")).to_be_visible()
        game = await snapshot(tab_b, path)
        assert game["status"] == "completed", game["status"]

        async with tab_a.expect_response(start_url) as rejected:
            release_a.set()
        response = await rejected.value
        assert response.status == 409, await response.text()
        assert (await response.json())["code"] == "SETTINGS_CHANGED"
        assert response.request.headers.get("x-settings-revision") == str(saved_a["last_event_id"])
        await expect(tab_a.locator("#game-error")).to_contain_text("Настройки изменились в другой вкладке")
        assert await snapshot(tab_a, path) == game
    finally:
        release_a.set()
        release_b.set()

    assert game["settings"]["setup_mode"] == "manual", game["settings"]["setup_mode"]
    assert answers_by_role(game)[HOLDING]["comfort_money"] == 122
    return {
        "setup_mode": "manual",
        "stale_start": "SETTINGS_CHANGED",
        "winning_status": game["status"],
        "winning_comfort_money": 122,
    }


async def check_result_retry(context, provider_state):
    provider_state.configure(pledges=FULL_PLEDGES, votes=ALL_FOR)
    page = await context.new_page()
    draft, path = await open_draft(page)
    await fill_answers(page, draft["scenario"]["questionnaires"], flexible_answers())

    def fail_result_write(record):
        return record["events"][-1]["type"] in {"game.completed", "game.failed"}

    retry = page.locator("#retry-result")
    with fail_writes_when(fail_result_write):
        await page.locator("#submit-settings-btn").click()
        await expect(page.locator("#result-error")).to_have_text("Не удалось рассчитать последствия. Повторите расчёт.")
        await expect(retry).to_be_visible()
        failed = await snapshot(page, path)
        assert failed["status"] == "failed"

    await retry.click()
    reveal = page.locator("#debate-open-final")
    await expect(reveal).to_be_visible()
    await reveal.click()
    await expect(page.locator("#outcome-title")).to_have_text("Открытая река")
    completed = await snapshot(page, path)
    assert completed["status"] == "completed"
    assert completed["vote_summary"] == failed["vote_summary"]
    assert completed["messages"] == failed["messages"]
    return {"failure_rendered": True, "retry_from_saved_votes": True}


async def check_assistant(page, path, *, recover):
    requests = []
    missing_ids = []

    async def with_partial_missing(route):
        body = route.request.post_data_json
        requests.append((body.get("message_ids"), bool(body.get("complete_from_journal"))))
        response = await route.fetch()
        assert response.ok, response.status
        report = await response.json()
        if len(requests) == 1:
            missing_ids.extend(finding["references"][0]["message_id"] for finding in report["findings"][1:])
            report["findings"] = report["findings"][:1]
            report["missing_message_ids"] = list(missing_ids)
        elif len(requests) == 2:
            report["findings"] = report["findings"][:1]
            report["missing_message_ids"] = missing_ids[1:]
        await route.fulfill(response=response, json=report)

    if recover:
        await page.route(f"**{path}/analysis", with_partial_missing)
    await page.locator("#open-assistant").click()
    role = page.locator(f'#analysis-roles-nav .role-link[data-role-id="{NGO}"]')
    await role.click()
    await page.locator(f'[data-analyze-role="{NGO}"]').click()
    await expect(page.get_by_text("Разобрано 4 из 4 реплик.", exact=True)).to_be_visible()
    await expect(page.locator(".finding-observation")).to_have_text([OBSERVATION] * 4)
    await expect(page.locator("#questionnaire-review-title")).to_have_text("Что изменить в анкете")
    await expect(page.locator(".questionnaire-advice").first).to_be_visible()
    if recover:
        assert requests == [(None, False), (missing_ids, False), (missing_ids[1:], True)], requests
    return {"assistant_findings": 4, "assistant_recovery": recover, "questionnaire_review_loaded": True}


async def check_outcome(case: OutcomeCase, context, provider_state):
    provider_state.configure(pledges=case.pledges, votes=case.votes)
    page = await context.new_page()
    draft, path = await open_draft(page)
    await fill_answers(page, draft["scenario"]["questionnaires"], flexible_answers())
    await expect(page.locator("#settings-progress")).to_have_text("Анкеты: 5 / 5")
    await page.locator("#submit-settings-btn").click()

    reveal = page.locator("#debate-open-final")
    await expect(reveal).to_be_visible()
    game = await snapshot(page, path)
    assert game["settings"]["setup_mode"] == "manual", game["settings"]["setup_mode"]
    assert game["protocol_status"] == case.protocol_status, game["protocol_status"]
    expected_for = sum(v == "for" for v in case.votes.values())
    assert game["vote_summary"]["for"] == expected_for, game["vote_summary"]
    assert len(game["messages"]) == draft["scenario"]["max_dialogue_messages"], len(game["messages"])

    article = page.locator("#final-text-content")
    await expect(article).to_be_hidden()
    await reveal.click()
    await expect(page.locator("#outcome-title")).to_have_text(case.title)
    expected_paragraphs = [
        part.strip() for part in re.split(r"\n\s*\n", game["result"]["herald_text"].strip()) if part.strip()
    ]
    assert expected_paragraphs, "Газета пуста"
    await expect(page.locator("#final-text-content p")).to_have_text(expected_paragraphs)

    expected_vote_status = "Протокол принят" if case.protocol_status == "accepted" else "Протокол не принят"
    await expect(page.locator("#final-votes .vote-status")).to_have_text(expected_vote_status)

    photo = page.locator("#consequence-photo")
    await expect(photo).to_be_visible()
    await expect(photo).to_have_attribute("src", f"/api/v1/illustrations/{case.outcome_id}.png")
    await page.wait_for_function("document.querySelector('#consequence-photo').naturalWidth > 0")

    assistant = await check_assistant(page, path, recover=case.outcome_id == "open_river")
    return {
        "outcome": case.outcome_id,
        "title": case.title,
        "protocol_status": case.protocol_status,
        "votes_for": expected_for,
        **assistant,
        "newspaper_rendered": True,
        "photo_loaded": True,
    }


async def run_browser_checks():
    """Run the offline Playwright browser checks and return structured evidence."""
    mobile = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
    cases = [
        ("local_autofill_and_clean_ui", check_local_autofill_and_clean_ui, {}),
        ("draft_recovery_and_direct_start", check_draft_recovery_and_direct_start, {}),
        ("competing_starts", check_competing_starts, {}),
        ("result_retry", check_result_retry, {}),
        *((case.outcome_id, partial(check_outcome, case), mobile) for case in OUTCOME_CASES),
    ]
    results = {}
    async with local_server() as (address, provider_state), async_playwright() as playwright:
        try:
            browser = await launch_chromium(playwright)
        except Error as error:
            raise RuntimeError(f"Не удалось запустить Chromium. {error}") from error
        try:
            for name, scenario, options in cases:
                context = await browser.new_context(base_url=address, reduced_motion="reduce", **options)
                context.set_default_timeout(10_000)
                errors = []
                context.on("weberror", lambda error: errors.append(error.error))
                try:
                    results[name] = await scenario(context, provider_state)
                    assert not errors, [str(error) for error in errors]
                except Exception as error:
                    raise RuntimeError(f"Браузерный сценарий {name}. {type(error).__name__}: {error}") from error
                finally:
                    await context.close()
        finally:
            await browser.close()
    return results

