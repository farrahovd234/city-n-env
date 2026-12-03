import unittest

from langchain_core.messages import AIMessage

from negotiation_game.delivery import SpeechReview, accepted_review, speech_numbers_match


class DeliveryTests(unittest.TestCase):
    def test_only_a_complete_unambiguous_review_approves_the_reply(self):
        approval = {"name": "SpeechReview", "args": {"faithful": True}, "id": "review"}
        approved = SpeechReview(faithful=True)
        valid = AIMessage(content="", tool_calls=[approval])
        self.assertTrue(accepted_review({"raw": valid, "parsed": approved}))
        self.assertFalse(accepted_review({"raw": valid, "parsed": SpeechReview(faithful=False)}))

        rejected_responses = (
            AIMessage(content="", tool_calls=[{**approval, "name": "PlayerTurn"}]),
            AIMessage(content="", tool_calls=[approval, {**approval, "id": "second"}]),
            AIMessage(content="", tool_calls=[approval], response_metadata={"finish_reason": "length"}),
        )
        for raw in rejected_responses:
            with self.subTest(raw=raw):
                self.assertFalse(accepted_review({"raw": raw, "parsed": approved}))

    def test_filter_allows_reformatting_checked_numbers_and_rejects_new_ones(self):
        facts = "Взнос 10 500 000 ₽. Срок 36 месяцев. Мощность 70%."
        self.assertTrue(speech_numbers_match("10,5 млн ₽ за 36 месяцев при 70% мощности.", facts))
        self.assertFalse(speech_numbers_match("Взнос 10,05 млн ₽.", facts))
        self.assertFalse(speech_numbers_match("Срок 48 месяцев.", facts))
