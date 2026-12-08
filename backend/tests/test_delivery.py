import unittest

from negotiation_game.delivery import (
    CUSTOM_INSTRUCTION_HEADING, InstructionFragment, InstructionPreview, strategy_with_preview, style_instructions,
)


class DeliveryTests(unittest.TestCase):
    def test_style_instructions_pass_tone_and_optional_guidance(self):
        neutral = style_instructions("neutral")
        self.assertIn("Избегай ненормативной лексики", neutral)
        self.assertNotIn("Пожелание к подаче речи", neutral)

        coarse = style_instructions("coarse", "Говори короткими фразами.")
        self.assertIn("Используй ненормативную лексику", coarse)
        self.assertNotIn("Избегай ненормативной лексики", coarse)
        self.assertIn("Пожелание к подаче речи: Говори короткими фразами.", coarse)

    def test_strategy_with_preview_keeps_only_applied_strategy_fragments(self):
        base = "[1. РОЛЬ]\nБазовая стратегия."
        original = base + CUSTOM_INSTRUCTION_HEADING + "Говори с паузами.\nПредложи еженедельные встречи."
        preview = InstructionPreview(
            tone="neutral",
            guidance="Говори с паузами.",
            fragments=[
                InstructionFragment(text="Говори с паузами.", status="applied", kind="style"),
                InstructionFragment(text="Запрещённый фрагмент.", status="blocked", kind=None),
                InstructionFragment(text="Предложи еженедельные встречи.", status="applied", kind="strategy"),
            ],
        )
        updated = strategy_with_preview(original, preview)
        self.assertEqual(updated, base + CUSTOM_INSTRUCTION_HEADING + "Предложи еженедельные встречи.")
