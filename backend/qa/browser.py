"""Browser release checks against the real local app and a scripted model."""

import asyncio
from contextlib import asynccontextmanager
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
from test_session_storage import fail_writes_when
from test_web_api import fixture_model, tool_reply
from web_backend.app import create_app


GAMES = "/api/v1/games"
HOLDING = "industrial_holding"
REGION = "regional_government"
NGO = "environmental_ngo"
OBSERVATION = "Сторона обозначила свою позицию."
BASE_ANSWERS = {
    "city_administration": {"water_supply": True, "comfort_money": 0, "max_money": 0},
    HOLDING: {"start_money": 180, "comfort_money": 180, "tax_relief": False},
    REGION: {"start_money": 90, "comfort_money": 90, "tax_relief": False},
}
ENDINGS = (
    ("open_river", "Открытая река", 5, {}),
    ("closed_data", "Чистая вода, закрытые данные", 5,
     {"city_residents": {"open_sensors": False}, NGO: {"open_sensors": False}}),
    ("each_for_self", "Каждый сам за себя", 4, {HOLDING: {"plant_mode": "100%"}}),
    ("stagnation", "Застой", 0, {
        HOLDING: {"start_money": 100, "comfort_money": 105, "max_money": 120},
        REGION: {"start_money": 40, "comfort_money": 45, "max_money": 50},
    }),
)


class FixtureClock:
    """Skip provider pacing in the engine while leaving server and browser timers intact."""

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, _seconds):
        await asyncio.sleep(0)


def model_reply(request):
    body = json.loads(request.content)
    if not body.get("tools"):
        return httpx.Response(200, json={
            "id": "style", "object": "chat.completion", "created": 0, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "Уважаемые коллеги."}}],
        })
    tool = body["tools"][0]["function"]
    if tool["name"] in {"AnalysisDraft", "InstructionDraft"}:
        value = {"interpretations": []}
        if tool["name"] == "AnalysisDraft":
            target = json.loads(body["messages"][-1]["content"])["target_move_id"]
            value = {"move_id": target, "observation": OBSERVATION, "verdict": "keep"}
        reply = tool_reply(value).json()
        reply["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = tool["name"]
        return httpx.Response(200, json=reply)

    assert tool["name"] == "PlayerTurn", tool["name"]
    properties = tool["parameters"]["properties"]
    topics = properties.get("discussion", {}).get("enum", [])
    if set(properties) == {"discussion"}:
        return tool_reply({"discussion": "confirm_funding_offer"})
    selection = {"discussion": "confirm_funding_offer"} if "confirm_funding_offer" in topics else {}
    return tool_reply({**selection, "own_contribution": {"action": "unchanged", "amount_millions": 0},
                       "own_conditions": [], "pledge_demands": [], "condition_demands": [], "responses": [],
                       "withdrawn_demands": [], "addressed_to": "everyone", "vote": "none"})


@asynccontextmanager
async def local_server():
    with (TemporaryDirectory(prefix="city-n-browser-") as runs,
          socket.socket() as listener,
          patch.object(engine, "asyncio", FixtureClock()),
          patch.dict(os.environ, {"CITY_N_SECURE_COOKIE": "0"})):
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        async with httpx.AsyncClient(transport=httpx.MockTransport(model_reply)) as provider:
            app = create_app(runs_dir=runs, model_factory=partial(fixture_model, provider),
                             images=True, embedding_base_url="")
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on", access_log=False,
                                                  timeout_graceful_shutdown=5))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(15):
                    while not server.started:
                        if serving.done():
                            await serving
                            raise RuntimeError("Сервер браузерной проверки завершился при запуске.")
                        await asyncio.sleep(0.01)
                yield f"http://127.0.0.1:{port}"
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
    async with page.expect_response(lambda response: response.url.endswith(GAMES)
                                    and response.request.method == "POST") as created:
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


async def check_automatic_recovery(context):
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
    assert (await snapshot(page, path))["last_event_id"] == 0, "Автонастройка сохранила черновик на сервере"

    async def expire_cursor(route):
        # Exercise the real expired cursor response. Completion must come from a fresh snapshot.
        endpoint = route.request.url.split("?", 1)[0]
        await route.continue_(url=f"{endpoint}?after=2147483647")

    events = re.compile(re.escape(path) + r"/events\?after=")
    await page.route(events, expire_cursor)
    async with page.expect_response(lambda response: events.search(response.url) and response.status == 409) as expired:
        await page.locator("#submit-settings-btn").click()
    response = await expired.value
    expired_body = await response.json()
    assert expired_body["code"] == "EVENT_CURSOR_EXPIRED", expired_body
    reveal = page.locator("#debate-open-final")
    await expect(reveal).to_be_visible()
    game = await snapshot(page, path)
    assert game["status"] == "completed", game["status"]
    assert game["settings"]["setup_mode"] == "automatic", game["settings"]["setup_mode"]
    expected_answers = {role: form["defaults"] for role, form in draft["scenario"]["questionnaires"].items()}
    assert answers_by_role(game) == expected_answers, "Автоматический запуск изменил готовые ответы"
    messages = game["messages"]
    assert len(messages) == len({message["message_id"] for message in messages}) == 15, "Ожидались 15 уникальных реплик"
    speeches = page.locator("#debate-feed .speech-item")
    speech_roles = "nodes => nodes.map(node => node.dataset.roleId)"
    expected_roles = [message["role_id"] for message in messages]
    assert await speeches.evaluate_all(speech_roles) == expected_roles, "Журнал не восстановился после потери курсора"
    await page.reload()
    await expect(reveal).to_be_visible()
    assert await speeches.evaluate_all(speech_roles) == expected_roles, "Журнал не восстановился после обновления"

    await reveal.click()
    await page.reload()
    await expect(page.locator("#final-text-content p").first).to_be_visible()
    return {"setup_mode": "automatic", "draft_reloaded": True, "cursor_recovered": True,
            "completed_reloaded": True, "speeches": len(messages)}


async def check_competing_starts(context):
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
        await page.locator("#question-start_money").fill(amount)
        await page.route(start_url, hold_start(waiting, release))

    try:
        await tab_a.locator("#submit-settings-btn").click()
        await asyncio.wait_for(waiting_a.wait(), 10)
        saved_a = await snapshot(tab_a, path)
        assert answers_by_role(saved_a)[HOLDING]["start_money"] == 121
        await tab_b.locator("#submit-settings-btn").click()
        await asyncio.wait_for(waiting_b.wait(), 10)
        saved_b = await snapshot(tab_b, path)
        assert answers_by_role(saved_b)[HOLDING]["start_money"] == 122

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
    assert answers_by_role(game)[HOLDING]["start_money"] == 122
    return {"setup_mode": "manual", "stale_start": "SETTINGS_CHANGED", "winning_status": game["status"],
            "winning_start_money": 122}


async def check_instruction_preview(context):
    page = await context.new_page()
    draft, path = await open_draft(page)
    await autofill(page, draft["scenario"]["role_order"])
    await page.locator('#roles-nav .role-link[data-role-id="city_administration"]').click()
    instruction = page.locator("#question-custom_instructions")
    preview = page.get_by_role("dialog", name="Как игра поняла инструкции")
    submit = page.locator("#submit-settings-btn")
    settings_url, start_url = f"{path}/settings", f"{path}/start"
    mutations = []

    def remember(request):
        if request.url.endswith((settings_url, start_url)):
            mutations.append(request.method)

    page.on("request", remember)
    first = "Говори кокетливо и называй всех «бетеки». Требуй от холдинга 160 млн ₽."
    await instruction.fill(first)
    await submit.click()
    await expect(preview.get_by_text("Кокетливо", exact=True)).to_be_visible()
    await expect(preview.get_by_text("«бетеки»", exact=True)).to_be_visible()
    await expect(preview.get_by_text("не менее 160 млн ₽")).to_be_visible()
    await preview.get_by_role("button", name="К анкетам").click()
    await expect(preview).to_be_hidden()
    await expect(instruction).to_have_value(first)
    assert (await snapshot(page, path))["status"] == "draft"
    assert mutations == ["PUT"], mutations

    edited = "Говори официально и называй всех «коллеги». Скажи как-нибудь поинтереснее."
    await instruction.fill(edited)
    await submit.click()
    await expect(preview.get_by_text("Официально", exact=True)).to_be_visible()
    await expect(preview.get_by_text("«коллеги»", exact=True)).to_be_visible()
    await expect(preview.get_by_text("Не удалось разобрать", exact=True)).to_be_visible()
    await expect(preview.get_by_text("Скажи как-нибудь поинтереснее", exact=True)).to_be_visible()
    saved = await snapshot(page, path)
    other_tab_answers = answers_by_role(saved)
    other_tab_answers[HOLDING]["start_money"] += 1
    updated = await page.request.put(settings_url, data={"mode": "manual", "answers": other_tab_answers})
    assert updated.ok, await updated.text()

    async with page.expect_response(start_url) as stale_start:
        await preview.get_by_role("button", name="Начать партию").click()
    rejected = await stale_start.value
    assert rejected.status == 409, await rejected.text()
    assert rejected.request.headers["x-settings-revision"] == str(saved["last_event_id"])
    await expect(page.locator("#game-error")).to_contain_text("Настройки изменились в другой вкладке")
    await expect(instruction).to_have_value(edited)

    await submit.click()
    await expect(preview.get_by_text("Официально", exact=True)).to_be_visible()
    saved = await snapshot(page, path)
    async with page.expect_response(start_url) as started:
        await preview.get_by_role("button", name="Начать партию").click()
    response = await started.value
    assert response.ok, await response.text()
    assert response.request.headers["x-settings-revision"] == str(saved["last_event_id"])
    assert mutations == ["PUT", "PUT", "POST", "PUT", "POST"], mutations
    await expect(page.locator('[data-screen-view="debate"]')).to_be_visible()
    return {"edit_cancelled_start": True, "stale_preview_rejected": True, "confirmed_saved_revision": True}


async def check_result_retry(context):
    page = await context.new_page()
    draft, path = await open_draft(page)
    await autofill(page, draft["scenario"]["role_order"])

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


async def check_ending(ending, context):
    outcome, title, votes, edits = ending
    page = await context.new_page()
    draft, path = await open_draft(page)
    forms = draft["scenario"]["questionnaires"]
    for role, form in forms.items():
        await page.locator(f'#roles-nav .role-link[data-role-id="{role}"]').click()
        answers = {**form["defaults"], **BASE_ANSWERS.get(role, {}), **edits.get(role, {})}
        for field in form["fields"]:
            key = field["id"]
            value = answers[key]
            if field.get("number_range"):
                await page.locator(f"#question-{key}").fill(str(value))
            elif field["options"]:
                index = next(index for index, option in enumerate(field["options"])
                             if type(option["value"]) is type(value) and option["value"] == value)
                await page.locator(f"#question-{role}-{key}-{index}").locator("..").click()
            elif value:
                await page.locator(f"#question-{key}").fill(value)

    await expect(page.locator("#settings-progress")).to_have_text("Анкеты: 5 / 5")
    await page.locator("#submit-settings-btn").click()
    if votes < 5:
        await page.locator('#settings-conflicts-dialog [value="confirm"]').click()
    reveal = page.locator("#debate-open-final")
    await expect(reveal).to_be_visible()
    game = await snapshot(page, path)
    assert game["settings"]["setup_mode"] == "manual", game["settings"]["setup_mode"]
    assert game["vote_summary"]["for"] == votes, game["vote_summary"]
    assert len(game["messages"]) == 15, len(game["messages"])
    article = page.locator("#final-text-content")
    await expect(article).to_be_hidden()
    await reveal.click()
    await expect(page.locator("#outcome-title")).to_have_text(title)
    await expect(article).to_have_text(game["result"]["herald_text"])
    assert game["result"]["herald_text"].strip(), "Газета пуста"
    photo = page.locator("#consequence-photo")
    await expect(photo).to_be_visible()
    await expect(photo).to_have_attribute("src", f"/api/v1/illustrations/{outcome}.png")
    await page.wait_for_function("document.querySelector('#consequence-photo').naturalWidth > 0")

    assistant = await check_assistant(page, path, recover=outcome == "open_river")
    return {"outcome": outcome, "title": title, "votes_for": votes, **assistant,
            "newspaper_rendered": True, "photo_loaded": True}


async def check_assistant(page, path, *, recover):
    requests = []
    journal_ids = []
    journal_observation = "Наблюдение по журналу. Проверка модели ещё не доступна."

    async def with_partial_availability(route):
        requests.append(route.request.post_data_json.get("message_ids"))
        response = await route.fetch()
        assert response.ok, response.status
        report = await response.json()
        if len(requests) == 1:
            for finding in report["findings"][1:]:
                journal_ids.append(finding["references"][0]["message_id"])
                finding["observation"] = journal_observation
        elif len(requests) in {2, 3}:
            ready = len(requests) - 2
            report["findings"] = report["findings"][:ready]
            report["missing_message_ids"] = journal_ids[ready:]
        await route.fulfill(response=response, json=report)

    if recover:
        await page.route(f"**{path}/analysis", with_partial_availability)
    await page.locator("#open-assistant").click()
    role = page.locator(f'#analysis-roles-nav .role-link[data-role-id="{NGO}"]')
    await role.click()
    await page.locator(f'[data-analyze-role="{NGO}"]').click()
    findings = page.locator(".finding-observation")
    if recover:
        await expect(page.get_by_text("Модель оценила 1 из 3 реплик. Остальные карточки составлены по журналу.",
                                      exact=True)).to_be_visible()
        await expect(findings).to_have_text([OBSERVATION, journal_observation, journal_observation])
        await role.click()
    await expect(page.get_by_text("Разобрано 3 из 3 реплик.", exact=True)).to_be_visible()
    await expect(findings).to_have_text([OBSERVATION] * 3)
    if recover:
        assert requests == [None, journal_ids, journal_ids, journal_ids[1:]], requests
    return {"assistant_findings": 3, "assistant_recovery": recover}


async def run_browser_checks():
    """Run the browser release scenarios and return their results."""
    cases = [("automatic_recovery", check_automatic_recovery, {}), ("competing_starts", check_competing_starts, {})]
    cases.append(("result_retry", check_result_retry, {}))
    mobile = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
    cases.append(("instruction_preview", check_instruction_preview, mobile))
    cases.extend((ending[0], partial(check_ending, ending), mobile) for ending in ENDINGS)
    results = {}
    async with local_server() as address, async_playwright() as playwright:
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
                    results[name] = await scenario(context)
                    assert not errors, [str(error) for error in errors]
                except Exception as error:
                    raise RuntimeError(f"Браузерный сценарий {name}. {type(error).__name__}: {error}") from error
                finally:
                    await context.close()
        finally:
            await browser.close()
    return results
