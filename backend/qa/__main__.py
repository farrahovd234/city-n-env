"""Run offline and live QA checks for City N."""

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys

BACKEND = Path(__file__).resolve().parent.parent


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Число повторов должно быть положительным.")
    return number


def main():
    parser = argparse.ArgumentParser(description="Проверки качества игры «Город N»")
    parser.add_argument("--live", action="store_true", help="Добавить живые партии против реальной модели")
    parser.add_argument("--live-only", action="store_true", help="Запустить только живые партии без офлайн-набора")
    parser.add_argument("--gigachat", action="store_true", help="Запустить локальный шлюз gpt2giga из backend/gpt2giga.env")
    parser.add_argument("--repeat", type=positive_int, default=1, help="Повторы каждого живого сценария (по умолчанию 1)")
    parser.add_argument("--report", type=Path, help="Сохранить отчёт в JSON")
    args = parser.parse_args()

    sys.path.insert(0, str(BACKEND / "tests"))
    report = {}
    status = 0
    try:
        if not args.live_only:
            print("Тесты бэкенда", flush=True)
            subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"],
                cwd=BACKEND,
                check=True,
            )
            report["backend_tests"] = "passed"

            from qa.rules import run_rule_checks
            print("Правила большинства, модель последствий v4 и восстановление после сбоя", flush=True)
            rules = asyncio.run(run_rule_checks())
            report["rules"] = rules
            print(
                f"  {rules['voting']['api_games']} проверок голосования · "
                f"{rules['consequences']['projection_cases']:,} комбинаций модели v{rules['consequences']['model_version']}",
                flush=True,
            )

            from qa.browser import run_browser_checks
            print("Браузерные сценарии (Playwright Chromium)", flush=True)
            browser = asyncio.run(run_browser_checks())
            report["browser"] = browser
            print(f"  Прошли: {', '.join(browser)}", flush=True)

        if args.live or args.live_only:
            from qa.live import run_live_checks
            live = asyncio.run(run_live_checks(args.repeat, launch_gigachat=args.gigachat))
            report["live"] = live
            if live.get("error"):
                print(live["error"], file=sys.stderr)
            parties = live["parties"]
            failed = sum(bool(party["issues"]) for party in parties)
            fallbacks = sum(len(party.get("fallback_turns", [])) for party in parties)
            filtered = sum(len(party.get("content_filter_calls", [])) for party in parties)
            print(
                f"  Партий {len(parties)} · с ошибками {failed} · "
                f"резервных ходов {fallbacks} · фильтр-лист {filtered}",
                flush=True,
            )
            status = int(bool(live.get("error")) or bool(failed))
    except (AssertionError, OSError, RuntimeError, ValueError, ExceptionGroup, subprocess.CalledProcessError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        print(report["error"], file=sys.stderr)
        status = 1
    finally:
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Отчёт: {args.report.resolve()}")
    print("Все запрошенные проверки прошли." if not status else "Есть непройденные проверки.")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
