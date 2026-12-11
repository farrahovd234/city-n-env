"""Read the exact model messages already recorded for a game run."""

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Preview model prompts from a saved run")
    parser.add_argument("result", type=Path, help="Path to a saved result.json")
    parser.add_argument("--output", type=Path, help="Write the preview to this file")
    args = parser.parse_args()
    data = json.loads(args.result.read_text(encoding="utf-8"))
    calls = data.get("calls", [])
    if not calls and isinstance(data.get("result"), dict):
        calls = data["result"].get("calls", [])
    if not calls:
        parser.error("No model calls with messages found in this result")
    sections = [
        "# Источники блоков",
        "Стратегия роли: анкета или PROMPT_CONFIG.py через web_backend/scenario.py. "
        "Регламент и задачи хода: PROMPT_CONFIG.py. "
        "Профиль, условия, состояние и история: negotiation_game/report.py; "
        "факты роли: движок через _rag_context(). "
        "Ниже приведены сообщения, фактически записанные перед вызовом модели.",
    ]
    for call in calls:
        if not call.get("messages"):
            continue
        sections.append(f"# {call.get('turn', '?')}: {call.get('player', '?')} — {call.get('phase', '?')}")
        for message in call["messages"]:
            sections.append(f"## {message['role']}\n\n{message['content']}")
    output = "\n\n".join(sections) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
