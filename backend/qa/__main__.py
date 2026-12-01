"""Run the release checks in a clean, local game environment."""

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
    parser = argparse.ArgumentParser(description="Проверки игры «Город N» перед мерджем")
    parser.add_argument("--live", action="store_true", help="Добавить партии с живой моделью")
    parser.add_argument("--repeat", type=positive_int, default=2, help="Повторы каждого живого сценария (по умолчанию 2)")
    parser.add_argument("--report", type=Path, help="Сохранить отчёт в JSON")
    args = parser.parse_args()

    sys.path.insert(0, str(BACKEND / "tests"))
    report = {}
    status = 0
    try:
        print("Тесты бэкенда", flush=True)
        subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests"],
            cwd=BACKEND, check=True,
        )
        report["backend_tests"] = "passed"

        from qa.rules import run_rule_checks
        print("Правила, последствия и восстановление после сбоя", flush=True)
        rules = asyncio.run(run_rule_checks())
        report["rules"] = rules
        print(f"  {rules['voting']['api_games']} проверок голосования · "
              f"{rules['consequences']['projection_cases']:,} комбинаций модели", flush=True)

        from qa.browser import run_browser_checks
        print("Браузерные сценарии", flush=True)
        browser = asyncio.run(run_browser_checks())
        report["browser"] = browser
        print(f"  Прошли: {', '.join(browser)}", flush=True)

        if args.live:
            from qa.live import run_live_checks
            live = asyncio.run(run_live_checks(args.repeat))
            report["live"] = live
            if live.get("error"):
                print(live["error"], file=sys.stderr)
            parties = live["parties"]
            failed = sum(bool(party["issues"]) for party in parties)
            fallbacks = sum(len(party.get("fallback_turns", [])) for party in parties)
            print(f"  Партий {len(parties)} · с ошибками {failed} · резервных ходов {fallbacks}", flush=True)
            status = int(bool(live.get("error")) or bool(failed))
    except (AssertionError, RuntimeError, ValueError, ExceptionGroup, subprocess.CalledProcessError) as exc:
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
