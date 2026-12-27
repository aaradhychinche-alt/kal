import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from kal.goal import parse_goal
from kal import web


CANCEL = "mera broadband cancel karo, router kharab hai, January ka paisa nahi dunga"


def canned(text="cancel my broadband, the router keeps dying", language="hi-IN"):
    class Heard:
        pass

    heard = Heard()
    heard.text = text
    heard.language = language
    heard.language_probability = 0.93
    return heard


class FakeDecision:
    def __init__(self, verdict="call", callable_probability=0.9, action="cancel", action_probability=0.92):
        self.verdict = verdict
        self.callable_probability = callable_probability
        self.action = action
        self.action_probability = action_probability


class StateTests(unittest.TestCase):
    def test_a_complete_note_prism_calls_is_ready(self):
        goal = parse_goal("cancel my broadband, the router keeps dying")
        self.assertEqual(web.state_for(goal, FakeDecision("call")), "ready")

    def test_a_note_prism_reads_as_something_else_is_not_a_call(self):
        goal = parse_goal("remind me to buy milk")
        self.assertEqual(web.state_for(goal, FakeDecision("no call", 0.04, "none", 0.8)), "not-a-call")

    def test_an_unsure_note_needs_one_more_detail(self):
        goal = parse_goal("cancel my broadband, the router keeps dying")
        self.assertEqual(web.state_for(goal, FakeDecision("ask", 0.65)), "needs-detail")

    def test_a_note_with_no_subject_needs_one_more_detail(self):
        goal = parse_goal("cancel")
        self.assertEqual(web.state_for(goal, FakeDecision("call")), "needs-detail")

    def test_without_prism_the_goal_decides(self):
        self.assertEqual(web.state_for(parse_goal("cancel my broadband"), None), "ready")
        self.assertEqual(web.state_for(parse_goal("hello"), None), "needs-detail")


class GuardTests(unittest.TestCase):
    def test_three_notes_then_the_fourth_is_refused(self):
        guard = web.Guard(max_runs=3, window=600)
        self.assertTrue(guard.allow("1.2.3.4", now=1000))
        self.assertTrue(guard.allow("1.2.3.4", now=1001))
        self.assertTrue(guard.allow("1.2.3.4", now=1002))
        self.assertFalse(guard.allow("1.2.3.4", now=1003))
        self.assertGreater(guard.retry_after("1.2.3.4", now=1003), 0)

    def test_another_address_is_not_affected(self):
        guard = web.Guard(max_runs=1, window=600)
        self.assertTrue(guard.allow("1.2.3.4", now=1000))
        self.assertTrue(guard.allow("5.6.7.8", now=1000))

    def test_the_window_rolls_over(self):
        guard = web.Guard(max_runs=1, window=10)
        self.assertTrue(guard.allow("1.2.3.4", now=1000))
        self.assertFalse(guard.allow("1.2.3.4", now=1005))
        self.assertTrue(guard.allow("1.2.3.4", now=1011))


class ReadNoteTests(unittest.TestCase):
    def _hear(self, mode="transcribe"):
        return lambda path, mode=None, **kwargs: canned(CANCEL)

    def test_the_pipeline_returns_the_note_the_goal_and_the_verdict(self):
        answer = web.read_note(
            "/tmp/x.webm",
            transcribe_fn=self._hear(),
            decide_fn=lambda text: FakeDecision("call"),
        )
        self.assertEqual(answer["state"], "ready")
        self.assertIn("broadband", answer["goal"]["subject"])
        self.assertEqual(answer["goal"]["months"], ["january"])
        self.assertEqual(answer["prism"]["verdict"], "call")
        self.assertEqual(answer["heard"]["language"], "hi-IN")
        self.assertTrue(answer["lines"])

    def test_a_note_that_is_not_a_call_says_so(self):
        answer = web.read_note(
            "/tmp/x.webm",
            transcribe_fn=lambda path, mode=None, **kw: canned("remind me to buy milk"),
            decide_fn=lambda text: FakeDecision("no call", 0.04, "none", 0.8),
        )
        self.assertEqual(answer["state"], "not-a-call")

    def test_prism_failing_does_not_lose_the_note(self):
        def broken(text):
            raise web.DecisionError("Sarvam Prism failed with status 402: Credit balance is empty")

        answer = web.read_note(
            "/tmp/x.webm",
            transcribe_fn=self._hear(),
            decide_fn=broken,
        )
        self.assertEqual(answer["state"], "ready")
        self.assertIn("Credit balance", answer["prism"]["error"])

    def test_the_lines_pair_what_was_said_with_its_english(self):
        pairs = web.split_lines("मेरा ब्रॉडबैंड बंद करो, राउटर खराब है।", "Cancel my broadband. The router is bad.")
        self.assertEqual(len(pairs), 2)
        self.assertIn("ब्रॉडबैंड", pairs[0]["said"])
        self.assertIn("broadband", pairs[0]["english"])

    def test_a_repeated_opening_is_not_shown_twice(self):
        pairs = web.split_lines(
            "मेरा ब्रॉडबैंड कैंसिल करो, राउटर खराब है, मेरा ब्रॉडबैंड",
            "Cancel my broadband. The router is bad. My broadband.",
        )
        self.assertEqual([pair["said"] for pair in pairs],
                         ["मेरा ब्रॉडबैंड कैंसिल करो", "राउटर खराब है"])

    def test_a_mismatch_is_shown_whole_rather_than_mispaired(self):
        # Two models read the same audio and disagree on how many sentences it held.
        pairs = web.split_lines("मेरा ब्रॉडबैंड बंद करो, राउटर खराब है, जनवरी का पैसा नहीं।", "Cancel my broadband.")
        self.assertEqual(len(pairs), 1)
        self.assertIn("जनवरी", pairs[0]["said"])
        self.assertEqual(pairs[0]["english"], "Cancel my broadband.")


class ServerTests(unittest.TestCase):
    """The guard rails over real HTTP, with the Sarvam calls stood in for."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        web.GUARD = web.Guard(max_runs=3, window=600)
        web.SESSIONS.clear()

    def _post(self, path, body, content_type="audio/webm"):
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=body, method="POST"
        )
        request.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def test_the_page_loads_and_has_no_sample_autoplay(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/" % self.port, timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIn("Record your note", page)
        self.assertIn("getUserMedia", page)
        self.assertIn("try a sample note", page.lower())
        self.assertNotIn("new Audio(", page)

    def test_a_note_too_large_is_refused_before_anything_is_sent(self):
        status, body = self._post("/api/run", b"x" * (web.MAX_AUDIO_BYTES + 1))
        self.assertEqual(status, 413)
        self.assertIn("2 MB", body["error"])

    def test_the_wrong_kind_of_file_is_refused(self):
        status, body = self._post("/api/run", b"hello", content_type="application/pdf")
        self.assertEqual(status, 415)

    def test_an_empty_recording_is_refused(self):
        status, body = self._post("/api/run", b"")
        self.assertEqual(status, 400)

    def test_the_fourth_note_in_the_window_is_refused(self):
        answer = {
            "state": "ready",
            "heard": {"text": CANCEL, "language": "hi-IN", "language_name": "Hindi (hi-IN)", "probability": 0.9},
            "english": CANCEL,
            "lines": [],
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "sentence": "Kal will call to cancel the broadband.", "ready": True},
        }
        with mock.patch.object(web, "read_note", return_value=dict(answer)):
            for _ in range(3):
                status, body = self._post("/api/run", b"x" * 2000)
                self.assertEqual(status, 200)
                self.assertIn("session", body)
            status, body = self._post("/api/run", b"x" * 2000)
        self.assertEqual(status, 429)
        self.assertIn("three notes", body["error"])

    def test_a_finished_call_moves_the_page_to_completed(self):
        answer = {
            "state": "ready",
            "heard": {"text": CANCEL, "language": "hi-IN", "language_name": "Hindi (hi-IN)", "probability": 0.9},
            "english": CANCEL,
            "lines": [],
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "sentence": "Kal will call to cancel the broadband.", "ready": True},
        }
        with mock.patch.object(web, "read_note", return_value=dict(answer)):
            status, body = self._post("/api/run", b"x" * 2000)
        session_id = body["session"]

        webhook = {
            "attempt_id": "a1",
            "status": "connected",
            "duration": 41.5,
            "final_agent_variables": {"disposition": "cancellation booked", "reference_number": "BRD-77120"},
            "interaction_transcript": [{"role": "agent", "en_text": "Hello."}],
            "webhook_config": {"url": "https://kal.example/hook", "metadata": {"session": session_id}},
        }
        status, body = self._post("/api/webhook", json.dumps(webhook).encode(), "application/json")
        self.assertEqual(status, 200)

        with urllib.request.urlopen(
            "http://127.0.0.1:%d/api/state?session=%s" % (self.port, session_id), timeout=10
        ) as response:
            state = json.loads(response.read().decode("utf-8"))
        self.assertEqual(state["state"], "completed")
        self.assertEqual(state["reference"], "BRD-77120")
        self.assertEqual(state["outcome"], "cancellation booked")

    def test_the_call_step_asks_for_a_number_before_it_asks_for_telephony(self):
        answer = {
            "state": "ready",
            "heard": {"text": CANCEL, "language": "hi-IN", "language_name": "Hindi (hi-IN)", "probability": 0.9},
            "english": CANCEL,
            "lines": [],
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "sentence": "Kal will call to cancel the broadband.", "ready": True},
        }
        with mock.patch.object(web, "read_note", return_value=dict(answer)):
            _, body = self._post("/api/run", b"x" * 2000)
        status, body = self._post(
            "/api/call", json.dumps({"session": body["session"], "to": ""}).encode(), "application/json"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "ready")
        self.assertIn("which number to ring", body["blocked"])

    def test_the_call_step_names_the_telephony_settings_it_is_missing(self):
        answer = {
            "state": "ready",
            "heard": {"text": CANCEL, "language": "hi-IN", "language_name": "Hindi (hi-IN)", "probability": 0.9},
            "english": CANCEL,
            "lines": [],
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "sentence": "Kal will call to cancel the broadband.", "ready": True},
        }
        with mock.patch.object(web, "read_note", return_value=dict(answer)):
            _, body = self._post("/api/run", b"x" * 2000)
        status, body = self._post(
            "/api/call",
            json.dumps({"session": body["session"], "to": "+918041234567"}).encode(),
            "application/json",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "ready")
        self.assertIn("SARVAM_VOICE_API_KEY", body["blocked"])
        self.assertIn("phone number", body["blocked"])


if __name__ == "__main__":
    unittest.main()
