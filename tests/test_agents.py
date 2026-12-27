import json
import unittest

from kal.agents import (
    AGENT_LANGUAGE_NAMES,
    CallError,
    agent_language,
    apply_report,
    build_call,
    e164,
    goal_variables,
    outbound_url,
    place_call,
    read_report,
)
from kal.config import ConfigError, VoiceSetup, missing_voice_settings, voice_setup
from kal.goal import parse_goal
from kal.state import CallState, Speaker

SETUP = VoiceSetup(
    api_key="voice-key",
    org_id="org-1",
    workspace_id="ws-1",
    app_id="kal-caller",
    app_version=3,
    connection_id="Exotel-Sarv-0f9a37e1",
    agent_phone_number="+918041234567",
)

FULL_ENV = {
    "SARVAM_VOICE_API_KEY": "voice-key",
    "SARVAM_VOICE_ORG_ID": "org-1",
    "SARVAM_VOICE_WORKSPACE_ID": "ws-1",
    "SARVAM_VOICE_APP_ID": "kal-caller",
    "SARVAM_VOICE_APP_VERSION": "3",
    "SARVAM_VOICE_CONNECTION_ID": "Exotel-Sarv-0f9a37e1",
    "SARVAM_VOICE_NUMBER": "+918041234567",
}

GOAL = parse_goal("cancel my broadband, the router keeps dying, I am not paying for January")


class SettingsTests(unittest.TestCase):
    def test_every_missing_setting_is_named_at_once(self):
        missing = missing_voice_settings({})
        self.assertEqual(len(missing), 7)
        names = [name for name, _ in missing]
        self.assertIn("SARVAM_VOICE_API_KEY", names)
        self.assertIn("SARVAM_VOICE_NUMBER", names)

    def test_the_error_says_where_each_value_lives(self):
        with self.assertRaises(ConfigError) as caught:
            voice_setup({})
        message = str(caught.exception)
        self.assertIn("SARVAM_VOICE_API_KEY", message)
        self.assertIn("Settings -> API Key", message)
        self.assertIn("phone number", message)
        self.assertIn("not the Indus key", message)

    def test_a_complete_environment_becomes_a_setup(self):
        setup = voice_setup(dict(FULL_ENV))
        self.assertEqual(setup.app_id, "kal-caller")
        self.assertEqual(setup.app_version, 3)
        self.assertEqual(setup.agent_phone_number, "+918041234567")

    def test_a_version_that_is_not_a_number_is_reported(self):
        env = dict(FULL_ENV, SARVAM_VOICE_APP_VERSION="latest")
        with self.assertRaises(ConfigError) as caught:
            voice_setup(env)
        self.assertIn("whole number", str(caught.exception))


class NumberTests(unittest.TestCase):
    def test_a_number_with_spaces_is_cleaned_up(self):
        self.assertEqual(e164("+91 80412 34567"), "+918041234567")

    def test_a_number_without_a_country_code_is_refused(self):
        with self.assertRaises(CallError):
            e164("8041234567")

    def test_junk_is_refused(self):
        with self.assertRaises(CallError):
            e164("call the broadband people")


class LanguageTests(unittest.TestCase):
    def test_a_language_kal_speaks_is_named_the_way_the_api_wants(self):
        self.assertEqual(agent_language("ta-IN"), "Tamil")
        self.assertEqual(agent_language("or-IN"), "Odia")
        self.assertIn(agent_language("hi-IN"), AGENT_LANGUAGE_NAMES)

    def test_a_language_kal_can_only_hear_does_not_start_a_call(self):
        self.assertEqual(agent_language("as-IN"), "")

    def test_no_language_is_no_language(self):
        self.assertEqual(agent_language(""), "")


class BuildCallTests(unittest.TestCase):
    def test_the_call_names_the_agent_the_line_and_the_number(self):
        payload = build_call(GOAL, "+918041234567", SETUP)
        app = payload["app_config"]
        self.assertEqual(app["app_id"], "kal-caller")
        self.assertEqual(app["app_version"], 3)
        self.assertEqual(app["connection_config"]["connection_id"], "Exotel-Sarv-0f9a37e1")
        self.assertEqual(app["connection_config"]["agent_phone_number"], "+918041234567")
        self.assertEqual(payload["user_config"]["user_phone_number"], "+918041234567")

    def test_the_goal_travels_as_variables(self):
        payload = build_call(GOAL, "+918041234567", SETUP)
        variables = payload["app_config"]["agent_variables"]
        self.assertEqual(variables["goal_action"], "cancel")
        self.assertIn("broadband", variables["goal_subject"])
        self.assertIn("january", variables["goal_months"])
        self.assertIn("Kal will call to cancel", variables["goal_sentence"])
        self.assertEqual(set(goal_variables(GOAL)), {
            "goal_action", "goal_subject", "goal_reason", "goal_months", "goal_sentence",
            "goal_points",
        })

    def test_the_language_the_agent_starts_in_is_the_note_language(self):
        payload = build_call(GOAL, "+918041234567", SETUP, language="ta-IN")
        self.assertEqual(payload["app_config"]["app_overrides"]["initial_language_name"], "Tamil")

    def test_no_override_is_sent_when_the_language_cannot_be_spoken(self):
        payload = build_call(GOAL, "+918041234567", SETUP, language="as-IN")
        self.assertNotIn("app_overrides", payload["app_config"])

    def test_a_webhook_is_only_sent_when_there_is_one(self):
        self.assertNotIn("webhook_config", build_call(GOAL, "+918041234567", SETUP))
        payload = build_call(
            GOAL, "+918041234567", SETUP,
            webhook_url="https://kal.example.com/hook", metadata={"goal": "broadband"},
        )
        self.assertEqual(payload["webhook_config"]["url"], "https://kal.example.com/hook")
        self.assertEqual(payload["webhook_config"]["metadata"], {"goal": "broadband"})

    def test_the_opening_line_the_105b_wrote_is_what_the_agent_says_first(self):
        payload = build_call(
            GOAL, "+918041234567", SETUP,
            language="hi-IN",
            opening_line="Namaste, main Kal bol raha hoon.",
        )
        overrides = payload["app_config"]["app_overrides"]
        self.assertEqual(overrides["initial_bot_message"], "Namaste, main Kal bol raha hoon.")
        self.assertEqual(overrides["initial_language_name"], "Hindi")

    def test_every_point_the_person_made_reaches_the_call(self):
        goal = parse_goal("cancel my broadband, the router keeps dying")
        goal.points = ["the January bill is wrong", "charged more than the plan"]
        variables = goal_variables(goal)
        self.assertEqual(variables["goal_points"],
                         "the January bill is wrong; charged more than the plan")

    def test_the_operator_keys_reach_the_agent(self):
        # So the live agent and the IVR component agree on how to reach a person.
        payload = build_call(GOAL, "+918041234567", SETUP)
        self.assertEqual(payload["app_config"]["agent_variables"]["ivr_operator_keys"], "0, 9")

    def test_the_url_carries_the_org_and_the_workspace(self):
        self.assertEqual(
            outbound_url(SETUP),
            "https://apps.sarvam.ai/api/outbounds/v1/orgs/org-1/workspaces/ws-1/outbounds",
        )


class PlaceCallTests(unittest.TestCase):
    def _transport(self, status, answer, seen=None):
        def send(url, headers, body, content_type, timeout):
            if seen is not None:
                seen.append((url, headers, json.loads(body.decode("utf-8"))))
            return status, answer

        return send

    def test_the_attempt_id_comes_back(self):
        seen = []
        attempt = place_call(
            GOAL, "+918041234567", setup=SETUP,
            transport=self._transport(200, {"attempt_id": "44b4f89d"}, seen),
        )
        self.assertEqual(attempt.attempt_id, "44b4f89d")
        url, headers, body = seen[0]
        self.assertTrue(url.endswith("/orgs/org-1/workspaces/ws-1/outbounds"))
        self.assertEqual(headers["X-API-Key"], "voice-key")
        self.assertEqual(body["user_config"]["user_phone_number"], "+918041234567")

    def test_a_refusal_names_the_reason(self):
        answer = {
            "error": {
                "message": "(401) Unauthorized",
                "data": {"details": "Invalid API key format."},
            }
        }
        with self.assertRaises(CallError) as caught:
            place_call(GOAL, "+918041234567", setup=SETUP, transport=self._transport(401, answer))
        self.assertIn("401", str(caught.exception))
        self.assertIn("Invalid API key format", str(caught.exception))

    def test_an_answer_without_an_attempt_id_is_an_error(self):
        with self.assertRaises(CallError):
            place_call(GOAL, "+918041234567", setup=SETUP, transport=self._transport(200, {}))

    def test_missing_settings_stop_before_anything_is_sent(self):
        called = []

        def send(*args, **kwargs):
            called.append(args)
            return 200, {"attempt_id": "x"}

        with self.assertRaises(ConfigError):
            place_call(GOAL, "+918041234567", setup=None, transport=send)
        self.assertEqual(called, [])


CONNECTED = {
    "attempt_id": "44b4f89d-252b-4585-ad2e-0ed5842cc6c5",
    "status": "connected",
    "channel_info": {"channel_type": "v2v", "channel_provider": "exotel", "agent_phone_number": "+91804XXXXXXX"},
    "app_id": "kal-caller",
    "app_version": 3,
    "duration": 16.83,
    "interaction_id": "20250920/1ae056a30013510b66a6a0",
    "failure_reason": None,
    "final_agent_variables": {
        "disposition": "cancellation booked",
        "reference_number": "BRD-77120",
    },
    "interaction_transcript": [
        {"role": "agent", "en_text": "Hello, I am calling to cancel a broadband line."},
        {"role": "user", "en_text": "Sure, may I have the account number?"},
    ],
}


class ReportTests(unittest.TestCase):
    def test_a_connected_call_carries_its_outcome_and_reference(self):
        report = read_report(CONNECTED)
        self.assertTrue(report.connected)
        self.assertEqual(report.reference, "BRD-77120")
        self.assertEqual(report.outcome, "cancellation booked")
        self.assertEqual(len(report.transcript), 2)
        self.assertIn("16.8s", report.summary())

    def test_a_reference_is_found_under_the_other_names_agents_use(self):
        payload = dict(CONNECTED, final_agent_variables={"ticket_id": "T-9"})
        self.assertEqual(read_report(payload).reference, "T-9")

    def test_an_unanswered_call_says_so(self):
        payload = {
            "attempt_id": "a1", "status": "no_answer", "duration": None,
            "final_agent_variables": None, "interaction_transcript": None,
            "failure_reason": None,
        }
        report = read_report(payload)
        self.assertFalse(report.connected)
        self.assertEqual(report.outcome, "call no_answer")
        self.assertEqual(report.reference, "")

    def test_a_failed_call_keeps_the_providers_reason(self):
        payload = {
            "attempt_id": "a2", "status": "failed",
            "failure_reason": "exotel: Phone number is registered under TRAI NDNC",
        }
        report = read_report(payload)
        self.assertIn("TRAI NDNC", report.summary())

    def test_a_payload_that_is_not_an_object_is_an_error(self):
        with self.assertRaises(CallError):
            read_report(["not", "a", "payload"])


class ApplyReportTests(unittest.TestCase):
    def test_the_call_lands_in_the_state_with_its_reference(self):
        state = CallState(goal=GOAL.sentence(), target="+918041234567")
        state.move_to("dialling")
        apply_report(state, read_report(CONNECTED))
        self.assertTrue(state.is_finished())
        self.assertEqual(state.reference, "BRD-77120")
        self.assertEqual(state.outcome, "cancellation booked")
        self.assertEqual([turn.speaker for turn in state.turns], [Speaker.KAL, Speaker.HUMAN])
        self.assertIn("Reference: BRD-77120", state.summary())

    def test_a_finished_call_is_not_rewritten(self):
        state = CallState(goal="x")
        state.finish("done", "R-1")
        apply_report(state, read_report(CONNECTED))
        self.assertEqual(state.reference, "R-1")


if __name__ == "__main__":
    unittest.main()
