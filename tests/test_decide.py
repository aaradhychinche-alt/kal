import json
import unittest

from kal.config import ConfigError
from kal.decide import (
    CALL_AT,
    STATE_PREFIX,
    INTENT_CRITERIA,
    NONE,
    PRISM_MODEL,
    PRISM_URL,
    SURE_AT,
    Decision,
    DecisionError,
    build_payload,
    decide,
    read_answers,
    sharpen,
)
from kal.goal import ACTIONS, parse_goal


def canned(callable_probability, action, action_probability, tokens=150, none_probability=None):
    probabilities = {name: 0.01 for name in INTENT_CRITERIA}
    probabilities[action] = action_probability
    if none_probability is not None:
        probabilities[NONE] = none_probability
    return {
        "model": PRISM_MODEL,
        "answers": {
            "callable": {"type": "noul", "noul": callable_probability},
            "intent": {
                "type": "choice",
                "choice": action,
                "confidence": 0.9,
                "probabilities": probabilities,
            },
        },
        "usage": {"input_tokens": tokens, "output_tokens": 0},
    }


class PayloadTests(unittest.TestCase):
    def test_the_request_is_one_state_and_two_typed_questions(self):
        payload = build_payload("  cancel my broadband  ")
        self.assertEqual(payload["model"], "sarvam-prism")
        self.assertTrue(payload["state"].endswith("cancel my broadband"))
        self.assertIn("assistant that makes phone calls", payload["state"])
        self.assertEqual(payload["questions"]["callable"]["type"], "noul")
        self.assertEqual(payload["questions"]["intent"]["type"], "choice")

    def test_generation_fields_are_never_sent(self):
        # Prism refuses temperature, max_tokens and stream with a 422.
        payload = build_payload("cancel my broadband")
        for field in ("temperature", "max_tokens", "stream", "images"):
            self.assertNotIn(field, payload)

    def test_every_action_the_rules_know_is_an_option(self):
        for action in ACTIONS:
            self.assertIn(action, INTENT_CRITERIA)
        self.assertIn(NONE, INTENT_CRITERIA)

    def test_an_empty_note_is_allowed_as_a_state(self):
        # Prism accepts an empty string and refuses a missing state.
        self.assertEqual(build_payload("")["state"].strip(), STATE_PREFIX.strip())


class ReadingAnswersTests(unittest.TestCase):
    def test_a_clear_call_note_is_a_call(self):
        decision = read_answers(canned(0.90, "cancel", 0.95))
        self.assertEqual(decision.verdict, "call")
        self.assertTrue(decision.wants_call)
        self.assertEqual(decision.action, "cancel")
        self.assertEqual(decision.tokens, 150)

    def test_a_reminder_is_not_a_call(self):
        decision = read_answers(canned(0.04, NONE, 0.81))
        self.assertEqual(decision.verdict, "no call")
        self.assertFalse(decision.wants_call)

    def test_a_half_sure_note_asks_the_person(self):
        decision = read_answers(canned(0.65, "cancel", 0.89))
        self.assertEqual(decision.verdict, "ask")
        self.assertTrue(decision.wants_call)
        self.assertLess(0.65, SURE_AT)

    def test_a_call_verdict_needs_a_sure_call_and_something_asked_for(self):
        self.assertEqual(read_answers(canned(0.95, "refund", 0.48, none_probability=0.02)).verdict, "call")
        self.assertEqual(read_answers(canned(0.5, "refund", 0.95)).verdict, "ask")
        self.assertEqual(read_answers(canned(0.95, "refund", 0.30, none_probability=0.60)).verdict, "no call")

    def test_two_nearby_actions_splitting_the_vote_do_not_stop_the_call(self):
        # A wrong bill reads as refund to some and dispute to others; both mean billing.
        decision = read_answers(canned(0.96, "refund", 0.48, none_probability=0.03))
        self.assertTrue(decision.wants_something)
        self.assertEqual(decision.verdict, "call")

    def test_none_is_never_a_call(self):
        decision = read_answers(canned(0.99, NONE, 0.99))
        self.assertEqual(decision.verdict, "no call")

    def test_describe_names_the_verdict_and_the_numbers(self):
        text = read_answers(canned(0.90, "cancel", 0.95)).describe()
        self.assertIn("90%", text)
        self.assertIn("cancel", text)
        self.assertIn("call", text)

    def test_an_answer_without_answers_is_an_error(self):
        with self.assertRaises(DecisionError):
            read_answers({"model": PRISM_MODEL})

    def test_an_answer_without_the_callable_question_is_an_error(self):
        with self.assertRaises(DecisionError):
            read_answers({"answers": {"intent": {"type": "choice", "choice": "cancel"}}})


class DecideTests(unittest.TestCase):
    def _transport(self, status, answer, seen=None):
        def send(url, headers, body, content_type, timeout):
            if seen is not None:
                seen.append((url, headers, json.loads(body.decode("utf-8"))))
            return status, answer

        return send

    def test_the_key_and_the_note_reach_prism(self):
        seen = []
        decision = decide(
            "cancel my broadband",
            api_key="test-key",
            transport=self._transport(200, canned(0.9, "cancel", 0.9), seen),
        )
        url, headers, body = seen[0]
        self.assertEqual(url, PRISM_URL)
        self.assertEqual(headers["api-subscription-key"], "test-key")
        self.assertTrue(body["state"].endswith("cancel my broadband"))
        self.assertEqual(decision.action, "cancel")

    def test_a_402_is_reported_with_the_message_sarvam_sent(self):
        answer = {"error": {"message": "Credit balance is empty", "code": "insufficient_quota_error"}}
        with self.assertRaises(DecisionError) as caught:
            decide("cancel my broadband", api_key="k", transport=self._transport(402, answer))
        self.assertIn("402", str(caught.exception))
        self.assertIn("Credit balance is empty", str(caught.exception))

    def test_a_missing_key_says_what_to_do(self):
        with self.assertRaises(ConfigError):
            decide("cancel my broadband", api_key="", transport=self._transport(200, canned(0.9, "cancel", 0.9)))


class SharpenTests(unittest.TestCase):
    def test_prism_names_the_action_the_rules_missed(self):
        # The rules do not know "kaata do", so they read no action at all.
        goal = parse_goal("broadband ka connection kaata do, router kharab hai")
        self.assertEqual(goal.action, "")
        sharper = sharpen(goal, Decision(callable_probability=0.85, action="cancel", action_probability=0.94))
        self.assertEqual(sharper.action, "cancel")
        self.assertEqual(sharper.subject, goal.subject)

    def test_the_rules_are_not_overruled_when_they_did_read_an_action(self):
        goal = parse_goal("refund the wrong charge on my electricity bill")
        sharper = sharpen(goal, Decision(callable_probability=0.9, action="cancel", action_probability=0.99))
        self.assertEqual(sharper.action, "refund")

    def test_an_unsure_action_is_not_adopted(self):
        goal = parse_goal("broadband ka connection kaata do")
        sharper = sharpen(goal, Decision(callable_probability=0.9, action="cancel", action_probability=0.55))
        self.assertEqual(sharper.action, "")

    def test_none_is_not_adopted(self):
        goal = parse_goal("something happened somewhere")
        sharper = sharpen(goal, Decision(callable_probability=0.9, action=NONE, action_probability=0.99))
        self.assertEqual(sharper.action, "")


if __name__ == "__main__":
    unittest.main()
