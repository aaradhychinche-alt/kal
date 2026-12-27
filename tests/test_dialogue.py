import json
import unittest

from kal.config import ConfigError
from kal.dialogue import (
    SARVAM_CHAT_MODEL,
    SARVAM_CHAT_MODEL_THINKING,
    DialogueError,
    build_messages,
    next_move,
    opening_line,
    read_reading,
    spoken_line,
)
from kal.goal import parse_goal

GOAL = parse_goal("cancel my broadband, the router keeps dying, I am not paying for January")


def completion(text, prompt_tokens=210, completion_tokens=24):
    return {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
        "request_id": "req-1",
    }


class MessageTests(unittest.TestCase):
    def test_the_goal_travels_as_a_sentence(self):
        messages = build_messages(GOAL.sentence())
        brief = messages[1]["content"]
        self.assertIn("Kal will call to cancel the broadband", brief)

    def test_the_language_is_named_in_its_own_script(self):
        messages = build_messages(GOAL.sentence(), language="ta-IN")
        instruction = messages[-1]["content"]
        self.assertIn("Tamil", instruction)
        self.assertIn("its own script", instruction)

    def test_a_language_that_cannot_be_spoken_says_so(self):
        messages = build_messages(GOAL.sentence(), language="as-IN")
        self.assertIn("cannot be spoken", messages[-1]["content"])

    def test_an_opening_line_has_no_turns_in_it(self):
        messages = build_messages(GOAL.sentence())
        self.assertEqual([message["role"] for message in messages], ["system", "system", "system"])
        self.assertNotIn("assistant", [message["role"] for message in messages])

    def test_with_no_language_given_the_note_decides_and_its_own_script_is_asked_for(self):
        messages = build_messages(GOAL.sentence())
        self.assertIn("own script", messages[-1]["content"])
        self.assertIn("not in Roman letters", messages[-1]["content"])


class NextMoveTests(unittest.TestCase):
    def _transport(self, status, answer, seen=None):
        def send(url, headers, body, content_type, timeout):
            if seen is not None:
                seen.append((url, headers, json.loads(body.decode("utf-8"))))
            return status, answer

        return send

    def test_the_reply_and_its_tokens_come_back(self):
        seen = []
        reply = next_move(
            GOAL.sentence(),
            language="hi-IN",
            api_key="k",
            transport=self._transport(200, completion("Main broadband band karwana chahta hoon."), seen),
        )
        self.assertIn("broadband", reply.text)
        self.assertEqual(reply.language, "hi-IN")
        self.assertEqual(reply.input_tokens, 210)
        self.assertEqual(reply.output_tokens, 24)
        url, headers, body = seen[0]
        self.assertEqual(url, "https://api.sarvam.ai/v1/chat/completions")
        self.assertEqual(headers["api-subscription-key"], "k")
        self.assertEqual(body["model"], SARVAM_CHAT_MODEL)
        self.assertEqual(SARVAM_CHAT_MODEL, "sarvam-105b-conversations")

    def test_the_call_asks_for_the_dialogue_variant_with_no_reasoning(self):
        seen = []
        next_move(
            GOAL.sentence(), api_key="k",
            transport=self._transport(200, completion("ok"), seen),
        )
        body = seen[0][2]
        self.assertEqual(body["model"], "sarvam-105b-conversations")
        self.assertNotIn("reasoning_effort", body)

    def test_the_reasoning_variant_is_told_to_skip_the_thinking(self):
        seen = []
        next_move(
            GOAL.sentence(), api_key="k", model=SARVAM_CHAT_MODEL_THINKING,
            transport=self._transport(200, completion("ok"), seen),
        )
        body = seen[0][2]
        self.assertEqual(body["model"], "sarvam-105b")
        self.assertIn("reasoning_effort", body)
        self.assertIsNone(body["reasoning_effort"])

    def test_an_answer_with_no_words_says_why(self):
        answer = {"choices": [{"message": {"content": None}, "finish_reason": "length"}]}
        with self.assertRaises(DialogueError) as caught:
            next_move(GOAL.sentence(), api_key="k", transport=self._transport(200, answer))
        self.assertIn("length", str(caught.exception))

    def test_the_cost_is_the_published_price(self):
        reply = next_move(
            GOAL.sentence(), api_key="k", transport=self._transport(200, completion("ok"))
        )
        # 210 tokens at Rs 10 per million, 24 at Rs 25 per million.
        self.assertAlmostEqual(reply.cost_inr(), 0.0027, places=6)

    def test_a_refusal_is_reported_with_the_message_sarvam_sent(self):
        answer = {"error": {"message": "Rate limit exceeded"}}
        with self.assertRaises(DialogueError) as caught:
            next_move(GOAL.sentence(), api_key="k", transport=self._transport(429, answer))
        self.assertIn("429", str(caught.exception))
        self.assertIn("Rate limit exceeded", str(caught.exception))

    def test_an_answer_without_a_message_is_an_error(self):
        with self.assertRaises(DialogueError):
            next_move(GOAL.sentence(), api_key="k", transport=self._transport(200, {"choices": []}))

    def test_a_missing_key_says_what_to_do(self):
        with self.assertRaises(ConfigError):
            next_move(GOAL.sentence(), api_key="", transport=self._transport(200, completion("x")))


class SpokenLineTests(unittest.TestCase):
    def test_quotes_are_not_read_out(self):
        self.assertEqual(spoken_line('"Namaste, main Kal bol raha hoon."'), "Namaste, main Kal bol raha hoon.")

    def test_a_second_line_is_dropped(self):
        self.assertEqual(spoken_line("Ek line.\nDoosri line."), "Ek line.")

    def test_whitespace_is_trimmed(self):
        self.assertEqual(spoken_line("   \n  Ek line.  \n "), "Ek line.")

    def test_empty_stays_empty(self):
        self.assertEqual(spoken_line(""), "")


class OpeningLineTests(unittest.TestCase):
    def test_the_opening_line_is_one_clean_utterance(self):
        def send(url, headers, body, content_type, timeout):
            return 200, completion('"Namaste, main Kal bol raha hoon. Broadband band karane ke liye."')

        reply = opening_line(GOAL, language="hi-IN", api_key="k", transport=send)
        self.assertTrue(reply.text.startswith("Namaste"))
        self.assertFalse(reply.text.startswith('"'))
        self.assertEqual(reply.language, "hi-IN")
        self.assertGreater(reply.cost_inr(), 0)


if __name__ == "__main__":
    unittest.main()


class ReadingRequestTests(unittest.TestCase):
    """The points list is read from one line and must not wander."""

    def send_with(self, reply):
        seen = {}

        def transport(url, headers, body, content_type, timeout):
            seen["body"] = json.loads(body)
            return 200, completion(reply)

        return transport, seen

    def test_the_points_are_read_at_temperature_zero(self):
        transport, seen = self.send_with('{"subject": "s", "reason": "r", "points": ["p"]}')
        read_reading("Mera broadband kaam nahi kar raha", api_key="k", transport=transport)
        self.assertEqual(seen["body"]["temperature"], 0.0)

    def test_the_points_prompt_asks_for_english_whatever_the_note(self):
        transport, seen = self.send_with('{"subject": "s", "reason": "r", "points": ["p"]}')
        read_reading("Mera broadband kaam nahi kar raha", api_key="k", transport=transport)
        system = seen["body"]["messages"][0]["content"]
        self.assertIn("in English", system)
        self.assertIn("translate", system)

    def test_a_point_is_never_dropped_for_sounding_like_another(self):
        transport, seen = self.send_with('{"subject": "s", "reason": "r", "points": ["p"]}')
        read_reading("note", api_key="k", transport=transport)
        system = seen["body"]["messages"][0]["content"]
        self.assertIn("never left out", system)
