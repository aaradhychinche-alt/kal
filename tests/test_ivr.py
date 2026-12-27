import json
import unittest

from kal.config import ConfigError
from kal.goal import parse_goal
from kal.ivr import (
    HOLD,
    IVR_OPERATOR_KEYS,
    IvrError,
    IvrSession,
    Menu,
    Option,
    build_payload,
    choose,
    parse_menu,
    review_call,
)

# The menus below are transcribed from published IVR listings, not from recordings.
# The three levels are ACT Fibernet's helpline as listed at
# https://www.indiacustomercare.com/act-fibernet-customer-care-numbers, a third-party
# page that publishes the menu a caller hears. The others are the shapes an Indian
# call centre menu comes in: a language choice, a numbered list, a hold recording and
# a request for a number. None of this has been heard on a live line by Kal.

ACT_LEVEL_1 = (
    "Thank you for calling ACT Fibernet. "
    "For existing customer press 1. "
    "For new home connection press 2. "
    "For new connection for office or enterprise press 3."
)

ACT_LEVEL_2 = "Press 1 for Broadband. Press 2 for Cable or Digital TV."

ACT_LEVEL_3 = (
    "Press 1 for Karnataka. Press 2 for Telangana. Press 3 for Tamil Nadu. "
    "Press 4 for Andhra Pradesh. Press 5 for Delhi, U.P. and Rajasthan. "
    "Press 6 for Maharashtra and Gujarat."
)

LANGUAGE_MENU = "Hindi ke liye 1 dabaiye. English ke liye 2 dabaiye."

NUMBERED_LIST = "1. Bill payment\n2. New connection\n3. Complaint"

HOLD_MESSAGE = "Your call is important to us. Please stay on the line. An executive will be with you shortly."

DIGIT_REQUEST = "Please enter your 10 digit mobile number registered with us."

BILLING_MENU = "Press 1 for billing. Press 2 for technical support. Press 0 to speak to an executive."

CANCEL_GOAL = parse_goal("cancel my broadband, the router keeps dying, I am not paying for January")
COMPLAIN_GOAL = parse_goal("complain about the broadband, nobody has fixed it for three weeks")


class ParseTests(unittest.TestCase):
    def test_the_first_level_of_a_real_menu(self):
        menu = parse_menu(ACT_LEVEL_1)
        self.assertEqual(menu.keys(), ["1", "2", "3"])
        self.assertIn("existing customer", menu.option("1").text.lower())

    def test_every_region_on_the_third_level(self):
        menu = parse_menu(ACT_LEVEL_3)
        self.assertEqual(menu.keys(), ["1", "2", "3", "4", "5", "6"])
        self.assertIn("Tamil Nadu", menu.option("3").text)

    def test_a_numbered_list_is_a_menu_too(self):
        menu = parse_menu(NUMBERED_LIST)
        self.assertEqual(menu.keys(), ["1", "2", "3"])
        self.assertEqual(menu.option("1").text, "Bill payment")

    def test_a_language_option_carries_its_language(self):
        menu = parse_menu(LANGUAGE_MENU)
        self.assertEqual(menu.keys(), ["1", "2"])
        self.assertEqual(menu.option("1").language, "hi-IN")
        self.assertEqual(menu.option("2").language, "en-IN")

    def test_a_hold_recording_is_not_a_menu(self):
        menu = parse_menu(HOLD_MESSAGE)
        self.assertFalse(menu.is_menu())
        self.assertFalse(menu.asks_for_digits)

    def test_a_request_for_a_number_is_read_as_one(self):
        menu = parse_menu(DIGIT_REQUEST)
        self.assertFalse(menu.is_menu())
        self.assertTrue(menu.asks_for_digits)

    def test_an_operator_key_is_just_another_option(self):
        menu = parse_menu(BILLING_MENU)
        self.assertIn("0", menu.keys())
        self.assertIn("executive", menu.option("0").text.lower())

    def test_hindi_menu_wording_is_understood(self):
        menu = parse_menu("1 दबाएं बिल के लिए। 2 दबाएं शिकायत के लिए।")
        self.assertEqual(menu.keys(), ["1", "2"])

    def test_nothing_said_is_not_a_menu(self):
        menu = parse_menu("")
        self.assertFalse(menu.is_menu())
        self.assertEqual(menu.describe(), "no keys")


def scripted_prism(state, body):
    """What Prism answered for each menu, so the session tests read like a real call."""
    if "existing customer" in state:
        return "1", 0.86
    if "Broadband" in state and "Cable" in state:
        return "1", 0.91
    if "Karnataka" in state:
        return HOLD, 0.72
    if "billing" in state and "technical" in state:
        return "1", 0.88
    if "something else entirely" in state:
        return "3", 0.9
    return HOLD, 0.7


def prism_from(script=None):
    """A transport that answers like Prism, keyed off the state it was sent."""
    def send(url, headers, body, content_type, timeout):
        payload = json.loads(body.decode("utf-8"))
        state = payload["state"]
        key, probability = (script or scripted_prism)(state, payload)
        return 200, prism_choice(key, probability)

    return send


def prism_choice(key, probability=0.9):
    probabilities = {"1": 0.01, "2": 0.01, HOLD: 0.01}
    probabilities[key] = probability
    return {"answers": {"option": {"type": "choice", "choice": key, "probabilities": probabilities}}}


class ChooseTests(unittest.TestCase):
    def _transport(self, status, answer, seen=None):
        def send(url, headers, body, content_type, timeout):
            if seen is not None:
                seen.append((url, headers, json.loads(body.decode("utf-8"))))
            return status, answer

        return send

    def test_prism_picks_the_key_and_the_reason_quotes_the_menu(self):
        seen = []
        choice = choose(
            parse_menu(ACT_LEVEL_2), CANCEL_GOAL, api_key="k",
            transport=self._transport(200, prism_choice("1"), seen),
        )
        self.assertEqual(choice.key, "1")
        self.assertEqual(choice.source, "prism")
        self.assertIn("Broadband", choice.because)
        url, headers, body = seen[0]
        self.assertEqual(url, "https://api.sarvam.ai/v2/systemone")
        self.assertEqual(headers["api-subscription-key"], "k")
        self.assertEqual(body["questions"]["option"]["type"], "choice")
        self.assertIn(HOLD, body["questions"]["option"]["criteria"])

    def test_the_menu_and_the_goal_both_reach_the_model(self):
        seen = []
        choose(
            parse_menu(ACT_LEVEL_2), CANCEL_GOAL, api_key="k",
            transport=self._transport(200, prism_choice("1"), seen),
        )
        state = seen[0][2]["state"]
        self.assertIn("Press 1 for Broadband", state)
        self.assertIn("Kal will call to cancel the broadband", state)

    def test_a_language_offer_is_taken_without_asking_a_model(self):
        def send(*args, **kwargs):
            raise AssertionError("Prism should not be called for a language choice")

        choice = choose(parse_menu(LANGUAGE_MENU), CANCEL_GOAL, language="hi-IN", api_key="k", transport=send)
        self.assertEqual(choice.source, "language")
        self.assertEqual(choice.key, "1")

    def test_a_language_the_menu_does_not_offer_goes_to_prism(self):
        seen = []
        choose(
            parse_menu(LANGUAGE_MENU), CANCEL_GOAL, language="ta-IN", api_key="k",
            transport=self._transport(200, prism_choice("2"), seen),
        )
        self.assertEqual(len(seen), 1)

    def test_the_language_the_note_was_left_in_is_the_one_picked(self):
        choice = choose(parse_menu(LANGUAGE_MENU), CANCEL_GOAL, language="en-IN", api_key="k", transport=None)
        self.assertEqual(choice.key, "2")
        self.assertEqual(choice.source, "language")

    def test_one_option_is_taken_as_it_is(self):
        menu = Menu(text="Press 1 to continue.", options=[Option("1", "continue")])
        choice = choose(menu, CANCEL_GOAL, api_key="k", transport=self._transport(200, prism_choice("1")))
        self.assertEqual(choice.key, "1")
        self.assertEqual(choice.source, "menu")

    def test_prism_saying_hold_is_kept_as_hold(self):
        choice = choose(
            parse_menu(ACT_LEVEL_3), CANCEL_GOAL, api_key="k",
            transport=self._transport(200, prism_choice(HOLD, 0.7)),
        )
        self.assertEqual(choice.key, HOLD)
        self.assertFalse(choice.is_key)

    def test_a_low_probability_is_not_a_decision(self):
        choice = choose(
            parse_menu(ACT_LEVEL_3), CANCEL_GOAL, api_key="k",
            transport=self._transport(200, prism_choice("2", 0.2)),
        )
        self.assertEqual(choice.key, HOLD)

    def test_a_menu_with_no_keys_holds(self):
        choice = choose(parse_menu(HOLD_MESSAGE), CANCEL_GOAL, api_key="k")
        self.assertEqual(choice.key, HOLD)
        self.assertEqual(choice.source, "menu")

    def test_without_prism_the_words_on_the_menu_decide(self):
        choice = choose(
            parse_menu(BILLING_MENU), CANCEL_GOAL, api_key="k",
            transport=self._transport(503, {"error": {"message": "overloaded"}}),
        )
        self.assertEqual(choice.source, "rules")
        self.assertEqual(choice.key, "1")
        self.assertIn("Prism was not reachable", choice.because)

    def test_a_complaint_looks_for_the_complaint_or_a_person(self):
        menu = parse_menu("Press 1 for billing. Press 2 for complaints and grievance. Press 0 for an executive.")
        choice = choose(
            menu, COMPLAIN_GOAL, api_key="k",
            transport=self._transport(503, {"error": {"message": "overloaded"}}),
        )
        self.assertIn(choice.key, ("2", "0"))

    def test_a_missing_key_stops_before_the_network(self):
        with self.assertRaises(ConfigError):
            choose(parse_menu(BILLING_MENU), CANCEL_GOAL, api_key="", transport=None)


class SessionTests(unittest.TestCase):
    def _hold_transport(self):
        return prism_from()

    def test_a_hold_recording_is_waited_out(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        move = session.next_move(HOLD_MESSAGE)
        self.assertEqual(move.kind, "wait")
        self.assertEqual(session.presses, [])

    def test_nothing_said_is_waited_out(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        self.assertEqual(session.next_move("").kind, "wait")

    def test_the_three_levels_of_a_real_ivr_are_walked(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        first = session.next_move(ACT_LEVEL_1)
        self.assertEqual(first.kind, "press")
        self.assertEqual(first.key, "1")  # the rules fallback reads "existing customer"
        second = session.next_move(ACT_LEVEL_2)
        self.assertEqual((second.kind, second.key), ("press", "1"))
        self.assertEqual(session.presses, ["1", "1"])

    def test_a_region_menu_with_no_region_in_the_request_stops_and_says_so(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        move = session.next_move(ACT_LEVEL_3)
        self.assertEqual(move.kind, "give_up")
        self.assertIn("no key to a person", move.because)

    def test_a_repeated_menu_zeroes_out_when_the_menu_offers_a_person(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        session.next_move(BILLING_MENU)
        move = session.next_move(BILLING_MENU)
        self.assertEqual(move.kind, "press")
        self.assertEqual(move.key, "0")
        self.assertIn("came round again", move.because)

    def test_a_repeated_menu_with_no_person_on_it_gives_up(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        session.next_move(ACT_LEVEL_3)
        session.next_move(ACT_LEVEL_3)
        move = session.next_move(ACT_LEVEL_3)
        self.assertEqual(move.kind, "give_up")

    def test_a_request_for_a_number_zeroes_out(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        move = session.next_move(DIGIT_REQUEST)
        self.assertEqual(move.kind, "press")
        self.assertIn(move.key, IVR_OPERATOR_KEYS)
        self.assertIn("number Kal does not have", move.because)

    def test_each_operator_key_is_tried_once_then_it_gives_up(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        first = session.next_move(DIGIT_REQUEST)
        second = session.next_move("Please enter your account number to continue.")
        third = session.next_move("Please enter the registered mobile number.")
        self.assertEqual(first.key, "0")
        self.assertEqual(second.key, "9")
        self.assertEqual(third.kind, "give_up")
        self.assertIn("not in the request", third.because)

    def test_the_press_budget_stops_the_loop(self):
        always_first = prism_from(lambda state, body: ("1", 0.95))
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=always_first, max_presses=2)
        session.next_move(BILLING_MENU)
        session.next_move("Press 1 for billing. Press 2 for payments.")
        move = session.next_move("Press 3 for something else entirely.")
        self.assertEqual(move.kind, "give_up")
        self.assertIn("pressed 2 keys", move.because)

    def test_a_key_that_was_never_offered_is_never_pressed(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        session.next_move(ACT_LEVEL_3)
        for key in session.presses:
            self.assertIn(key, parse_menu(ACT_LEVEL_3).keys())

    def test_the_summary_reads_like_a_sentence(self):
        session = IvrSession(CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        session.next_move(ACT_LEVEL_1)
        self.assertIn("pressed 1", session.summary())


class ReviewTests(unittest.TestCase):
    def _hold_transport(self):
        return prism_from()

    def test_a_call_that_got_through_the_tree(self):
        transcript = [
            {"role": "agent", "en_text": "Hello, I am calling to cancel a broadband line."},
            {"role": "user", "en_text": ACT_LEVEL_1},
            {"role": "user", "en_text": ACT_LEVEL_2},
            {"role": "user", "en_text": "Please hold while I connect you to an executive."},
            {"role": "user", "en_text": "This is Priya, how can I help?"},
        ]
        review = review_call(transcript, CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        self.assertEqual(review.menus, 2)
        self.assertEqual(review.presses, ["1", "1"])
        self.assertEqual(review.ended, "press")
        self.assertIn("pressed 1, 1", review.summary())

    def test_a_call_that_died_at_the_region_menu(self):
        transcript = [
            {"role": "user", "en_text": ACT_LEVEL_1},
            {"role": "user", "en_text": ACT_LEVEL_2},
            {"role": "user", "en_text": ACT_LEVEL_3},
        ]
        review = review_call(transcript, CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        self.assertEqual(review.ended, "give_up")
        self.assertIn("Karnataka", review.stuck_at)
        self.assertIn("Stopped at", review.summary())

    def test_a_call_with_no_menu_at_all(self):
        transcript = [{"role": "agent", "en_text": "Hello."}, {"role": "user", "en_text": "Speaking."}]
        review = review_call(transcript, CANCEL_GOAL, api_key="k", transport=self._hold_transport())
        self.assertEqual(review.menus, 0)
        self.assertEqual(review.ended, "nothing heard")

    def test_the_payload_offers_only_keys_that_were_on_the_menu(self):
        payload = build_payload(parse_menu(BILLING_MENU), CANCEL_GOAL)
        criteria = payload["questions"]["option"]["criteria"]
        self.assertEqual(set(criteria), {"1", "2", "0", HOLD})


if __name__ == "__main__":
    unittest.main()
