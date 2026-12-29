import http.cookiejar
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from kal.goal import parse_goal
from kal import web


CONNECTED_CALL = {
    "attempt_id": "a-finished",
    "attempted_at": "2026-12-29T13:52:30",
    "start_datetime": "2026-12-29T13:52:30",
    "end_datetime": "2026-12-29T13:53:12",
    "duration_in_seconds": 42.5,
    "connectivity_status": "connected",
    "agent_variables": {},
}

LIVE_CALL = {
    "attempt_id": "a-live",
    "attempted_at": "2026-12-29T14:20:00",
    "start_datetime": "2026-12-29T14:20:00",
    "end_datetime": None,
    "duration_in_seconds": None,
    "connectivity_status": "connected",
    "agent_variables": {},
}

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


def heard(text, language):
    class Heard:
        pass

    item = Heard()
    item.text = text
    item.language = language
    item.language_probability = 0.93
    return item


def hearing(by_mode):
    """A stand-in for Saaras that answers differently for each mode."""
    seen = []

    def hear(path, mode=None, **kwargs):
        seen.append(mode)
        text, language = by_mode.get(mode, ("", "hi-IN"))
        return heard(text, language)

    hear.modes = seen
    return hear


HINDI_NATIVE = "मेरा ब्रॉडबैंड कैंसिल करो, राउटर खराब है, जनवरी का पैसा नहीं दूँगा"
HINDI_ROMAN = "mera broadband cancel karo, router kharab hai, january ka paisa nahi dunga"
ENGLISH = "cancel my broadband, the router is bad, I will not pay for January"


class ReadNoteTests(unittest.TestCase):
    def test_the_pipeline_returns_the_note_the_goal_and_the_verdict(self):
        hear = hearing({"transcribe": (HINDI_NATIVE, "hi-IN"),
                        "translit": (HINDI_ROMAN, "hi-IN"),
                        "translate": (ENGLISH, "en-IN")})
        answer = web.read_note("/tmp/x.webm", transcribe_fn=hear, decide_fn=lambda text: FakeDecision("call"))
        self.assertEqual(answer["state"], "ready")
        self.assertIn("broadband", answer["goal"]["subject"])
        self.assertEqual(answer["goal"]["months"], ["january"])
        self.assertEqual(answer["prism"]["verdict"], "call")
        self.assertEqual(answer["heard"]["language"], "hi-IN")
        self.assertEqual(answer["transcript"]["primary"], HINDI_ROMAN)
        self.assertEqual(answer["transcript"]["primary_label"], "Hinglish")
        self.assertEqual(sorted(answer["transcript"]), ["primary", "primary_label"])

    def test_a_hindi_note_is_read_twice_and_a_roman_line_comes_first(self):
        """The script and the Roman line, and no English copy: the note is shown once."""
        hear = hearing({"transcribe": (HINDI_NATIVE, "hi-IN"),
                        "translit": (HINDI_ROMAN, "hi-IN"),
                        "translate": (ENGLISH, "en-IN")})
        web.read_note("/tmp/x.webm", transcribe_fn=hear, decide_fn=lambda text: FakeDecision("call"))
        self.assertEqual(sorted(hear.modes), ["transcribe", "translit"])

    def test_another_language_keeps_its_own_script_and_is_read_once(self):
        tamil = "என் பிராட்பேண்ட் வேலை செய்யவில்லை"
        hear = hearing({"transcribe": (tamil, "ta-IN")})
        answer = web.read_note("/tmp/x.webm", transcribe_fn=hear, decide_fn=lambda text: FakeDecision("call"))
        self.assertEqual(answer["transcript"]["primary"], tamil)
        self.assertIn("Tamil", answer["transcript"]["primary_label"])
        self.assertEqual(hear.modes, ["transcribe"])

    def test_the_models_read_the_same_one_line_the_page_shows(self):
        """Prism, the goal parser and the points list all read the line the person sees."""
        read_text = []

        def judge(text):
            read_text.append(text)
            return FakeDecision("call")

        def points(text):
            read_text.append(text)
            return web.Reading(subject="broadband connection", reason="not working", points=["one"])

        hear = hearing({"transcribe": (HINDI_NATIVE, "hi-IN"), "translit": (HINDI_ROMAN, "hi-IN")})
        web.read_note("/tmp/x.webm", transcribe_fn=hear, decide_fn=judge, reading_fn=points)
        self.assertEqual(read_text, [HINDI_ROMAN, HINDI_ROMAN])

    def test_every_point_the_person_made_is_in_the_answer_and_the_call(self):
        friend = ("mera broadband kaam nahi kar raha. router baar baar band ho jaata hai. "
                  "january ka bill galat aaya hai, plan se zyada charge kiya hai. "
                  "main pune mein rehta hoon. mujhe ye connection cancel karna hai.")
        five = [
            "The broadband is not working.",
            "The router keeps shutting down and needs a reset every morning.",
            "The January bill is wrong: more was charged than the plan.",
            "He lives in Pune.",
            "He wants the connection cancelled and the account closed.",
        ]
        hear = hearing({"transcribe": (friend, "hi-IN"),
                        "translit": (friend, "hi-IN"),
                        "translate": (friend, "en-IN")})
        answer = web.read_note(
            "/tmp/x.webm",
            transcribe_fn=hear,
            decide_fn=lambda text: FakeDecision("call"),
            reading_fn=lambda text: web.Reading(subject="broadband connection",
                                                reason="not working and overcharged",
                                                points=five),
        )
        self.assertEqual(answer["goal"]["points"], five)
        self.assertEqual(answer["goal"]["subject"], "broadband connection")
        self.assertEqual(answer["goal"]["reason"], "not working and overcharged")
        self.assertIn("Points to raise", answer["goal"]["brief"])
        self.assertEqual(answer["points_error"], "")

    def test_a_model_that_cannot_list_points_does_not_lose_the_note(self):
        def broken(text):
            raise web.DialogueError("Sarvam 105B failed with status 429: slow down")

        hear = hearing({"transcribe": (HINDI_NATIVE, "hi-IN"),
                        "translit": (HINDI_ROMAN, "hi-IN"),
                        "translate": (ENGLISH, "en-IN")})
        answer = web.read_note("/tmp/x.webm", transcribe_fn=hear,
                               decide_fn=lambda text: FakeDecision("call"), reading_fn=broken)
        self.assertEqual(answer["goal"]["points"], [])
        self.assertEqual(answer["state"], "ready")
        self.assertIn("429", answer["points_error"])

    def test_a_note_that_is_not_a_call_says_so(self):
        hear = hearing({"transcribe": ("remind me to buy milk", "en-IN"),
                        "translate": ("remind me to buy milk", "en-IN")})
        answer = web.read_note("/tmp/x.webm", transcribe_fn=hear,
                               decide_fn=lambda text: FakeDecision("no call", 0.04, "none", 0.8))
        self.assertEqual(answer["state"], "not-a-call")

    def test_prism_failing_does_not_lose_the_note(self):
        def broken(text):
            raise web.DecisionError("Sarvam Prism failed with status 402: Credit balance is empty")

        hear = hearing({"transcribe": (HINDI_NATIVE, "hi-IN"),
                        "translit": (HINDI_ROMAN, "hi-IN"),
                        "translate": (ENGLISH, "en-IN")})
        answer = web.read_note("/tmp/x.webm", transcribe_fn=hear, decide_fn=broken)
        self.assertEqual(answer["state"], "ready")
        self.assertIn("Credit balance", answer["prism"]["error"])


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
        web.GUARD = web.Guard(max_runs=web.MAX_RUNS_PER_WINDOW, window=600)
        web.SESSIONS.clear()
        with web.VISITORS_LOCK:
            web.VISITORS.clear()
        # A browser keeps its cookie; this client has to as well, or every request
        # would arrive as a brand-new visitor with its own empty state.
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def _post(self, path, body, content_type="audio/webm"):
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=body, method="POST"
        )
        request.add_header("Content-Type", content_type)
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def _get(self, path):
        try:
            with self.opener.open("http://127.0.0.1:%d%s" % (self.port, path), timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def _second_visitor(self):
        """Another person: a different cookie jar, and nothing else in common."""
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def test_the_page_loads_and_has_no_sample_autoplay(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/" % self.port, timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIn("Record your note", page)
        self.assertIn("getUserMedia", page)
        self.assertIn("requestData", page)
        self.assertIn("recorder.start(500)", page)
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
            "transcript": {"primary": CANCEL, "primary_label": "Hinglish"},
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "points": ["the January bill is wrong"],
                     "sentence": "Kal will call to cancel the broadband.",
                     "brief": "Kal will call to cancel the broadband.",
                     "ready": True},
        }
        with mock.patch.object(web, "read_note", return_value=dict(answer)):
            for _ in range(web.MAX_RUNS_PER_WINDOW):
                status, body = self._post("/api/run", b"x" * 2000)
                self.assertEqual(status, 200)
                self.assertIn("session", body)
            status, body = self._post("/api/run", b"x" * 2000)
        self.assertEqual(status, 429)
        self.assertIn("six notes", body["error"])

    def test_a_finished_call_moves_the_page_to_completed(self):
        answer = {
            "state": "ready",
            "heard": {"text": CANCEL, "language": "hi-IN", "language_name": "Hindi (hi-IN)", "probability": 0.9},
            "transcript": {"primary": CANCEL, "primary_label": "Hinglish"},
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "points": ["the January bill is wrong"],
                     "sentence": "Kal will call to cancel the broadband.",
                     "brief": "Kal will call to cancel the broadband.",
                     "ready": True},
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

        status, state = self._get("/api/state?session=%s" % session_id)
        self.assertEqual(status, 200)
        self.assertEqual(state["state"], "completed")
        self.assertEqual(state["reference"], "BRD-77120")
        self.assertEqual(state["outcome"], "cancellation booked")

    def test_the_call_step_is_a_dry_run_when_no_line_is_connected(self):
        with mock.patch.object(web, "read_note", return_value=self._answer()):
            _, body = self._post("/api/run", b"x" * 2000)
        status, body = self._post(
            "/api/call", json.dumps({"session": body["session"], "to": ""}).encode(), "application/json"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "dry-run")
        self.assertTrue(body["dry_run"])
        self.assertIn("nothing was dialled", body["why"])
        labels = [step["label"] for step in body["script"]["steps"]]
        self.assertEqual(labels[0], "opens")
        self.assertEqual(labels[-1], "closes")

    def test_a_dry_run_still_needs_no_number_and_never_names_settings(self):
        with mock.patch.object(web, "read_note", return_value=self._answer()):
            _, body = self._post("/api/run", b"x" * 2000)
        status, body = self._post(
            "/api/call",
            json.dumps({"session": body["session"], "to": "+918041234567"}).encode(),
            "application/json",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "dry-run")
        # A judge never sees an environment variable name or a refusal.
        self.assertNotIn("SARVAM_VOICE", json.dumps(body))
        self.assertNotIn("blocked", body)

    def test_the_dry_run_script_is_built_from_this_notes_ask(self):
        with mock.patch.object(web, "read_note", return_value=self._answer()):
            _, body = self._post("/api/run", b"x" * 2000)
        _, body = self._post(
            "/api/call", json.dumps({"session": body["session"], "to": ""}).encode(), "application/json"
        )
        spoken = " ".join(step["text"] for step in body["script"]["steps"])
        self.assertIn("broadband", spoken)
        self.assertIn("cancel", spoken)
        self.assertIn("reference number", spoken)
        # No invented result: no reference number, no outcome, no transcript.
        self.assertNotIn("reference", body)
        self.assertNotIn("outcome", body)
        self.assertNotIn("attempt_id", body)

    # --- one visitor's note is never another visitor's note -----------------

    def _answer(self):
        return {
            "state": "ready",
            "heard": {"text": CANCEL, "language": "hi-IN", "language_name": "Hindi (hi-IN)", "probability": 0.9},
            "transcript": {"primary": CANCEL, "primary_label": "Hinglish"},
            "language": {"answer": "hi-IN", "answer_name": "Hindi", "partial": False},
            "goal": {"action": "cancel", "subject": "broadband", "reason": "", "months": [],
                     "points": ["the January bill is wrong"],
                     "sentence": "Kal will call to cancel the broadband.",
                     "brief": "Kal will call to cancel the broadband.",
                     "ready": True},
        }

    def _leave_a_note(self):
        with mock.patch.object(web, "read_note", return_value=self._answer()):
            return self._post("/api/run", b"x" * 2000)

    def test_a_visitor_is_given_their_own_identity(self):
        self._leave_a_note()
        cookies = [cookie for cookie in self.jar if cookie.name == web.VISITOR_COOKIE]
        self.assertEqual(len(cookies), 1)
        self.assertRegex(cookies[0].value, r"^[0-9a-f]{32}$")

    def test_one_visitors_note_is_invisible_to_another(self):
        status, body = self._leave_a_note()
        self.assertEqual(status, 200)
        other = self._second_visitor()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            other.open("http://127.0.0.1:%d/api/state?session=%s" % (self.port, body["session"]), timeout=10)
        self.assertEqual(caught.exception.code, 404)

    def test_the_call_list_is_the_networks_record_and_not_a_visitors(self):
        # The calls page reads what the phone network recorded, so it is the same
        # for everybody: there is nothing per visitor to keep apart.
        other = self._second_visitor()
        with mock.patch.object(web, "attempts_recent", return_value=[CONNECTED_CALL]), \
                mock.patch.object(web, "CALLS_CACHE", {"at": 0.0, "payload": None}):
            _, mine = self._get("/api/jobs")
            with other.open("http://127.0.0.1:%d/api/jobs" % self.port, timeout=10) as response:
                theirs = json.loads(response.read().decode("utf-8"))
        self.assertEqual(mine["history"], theirs["history"])
        self.assertEqual(len(mine["history"]), 1)

    def test_a_second_visitor_cannot_ring_the_first_visitors_note(self):
        _, body = self._leave_a_note()
        other = self._second_visitor()
        request = urllib.request.Request(
            "http://127.0.0.1:%d/api/call" % self.port,
            data=json.dumps({"session": body["session"], "to": "+918041234567"}).encode(),
            method="POST",
        )
        request.add_header("Content-Type", "application/json")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            other.open(request, timeout=10)
        self.assertEqual(caught.exception.code, 404)

    def test_a_finished_call_is_in_the_history_and_a_live_one_is_active(self):
        with mock.patch.object(web, "attempts_recent", return_value=[CONNECTED_CALL, LIVE_CALL]), \
                mock.patch.object(web, "CALLS_CACHE", {"at": 0.0, "payload": None}):
            status, body = self._get("/api/jobs")
        self.assertEqual(status, 200)
        self.assertEqual([call["id"] for call in body["history"]], ["a-finished"])
        self.assertEqual([call["id"] for call in body["active"]], ["a-live"])
        finished = body["history"][0]
        self.assertEqual(finished["status"], "connected")
        self.assertAlmostEqual(finished["duration"], 42.5)

    def test_the_call_list_survives_a_reload(self):
        with mock.patch.object(web, "attempts_recent", return_value=[CONNECTED_CALL]), \
                mock.patch.object(web, "CALLS_CACHE", {"at": 0.0, "payload": None}):
            _, first = self._get("/api/jobs")
            _, second = self._get("/api/jobs")
        self.assertEqual(first, second)
        self.assertEqual(len(first["history"]), 1)

    def test_a_job_with_no_line_is_a_dry_run_that_carries_its_script(self):
        _, body = self._leave_a_note()
        request = urllib.request.Request(
            "http://127.0.0.1:%d/api/call" % self.port,
            data=json.dumps({"session": body["session"], "to": "+918041234567"}).encode(),
            method="POST",
        )
        request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=10) as response:
            answer = json.loads(response.read().decode("utf-8"))
        self.assertEqual(answer["state"], "dry-run")
        self.assertIn("no phone line is connected", answer["why"])
        steps = answer["script"]["steps"]
        self.assertGreater(len(steps), 3)
        self.assertEqual(steps[0]["label"], "opens")

    def test_the_page_shows_a_labelled_dry_run_instead_of_an_error(self):
        page = web.PAGE
        self.assertIn('dry run, no phone line connected', page)
        self.assertIn('Nothing was dialled and no call was made', page)
        self.assertIn("data.state === 'dry-run'", page)
        self.assertIn('Dry run, no number configured', web.STATE_LABELS["dry-run"])

    def test_the_jobs_page_is_served(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/jobs" % self.port, timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertIn("Every call Kal has made", page)
        self.assertIn('id="active"', page)
        self.assertIn('id="history"', page)
        self.assertIn("/api/jobs", page)

    def test_the_note_limit_belongs_to_the_visitor_not_the_address(self):
        with mock.patch.object(web, "read_note", return_value=self._answer()):
            for _ in range(web.MAX_RUNS_PER_WINDOW):
                status, _ = self._post("/api/run", b"x" * 2000)
                self.assertEqual(status, 200)
            status, body = self._post("/api/run", b"x" * 2000)
            self.assertEqual(status, 429)
            other = self._second_visitor()
            request = urllib.request.Request(
                "http://127.0.0.1:%d/api/run" % self.port, data=b"x" * 2000, method="POST"
            )
            request.add_header("Content-Type", "audio/webm")
            with other.open(request, timeout=10) as response:
                self.assertEqual(response.status, 200)


if __name__ == "__main__":
    unittest.main()


class PhotoTests(unittest.TestCase):
    """A photo of a handwritten list, read into tasks on the page."""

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
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def _post(self, body, content_type="image/jpeg"):
        request = urllib.request.Request(
            "http://127.0.0.1:%d/api/photo" % self.port, data=body, method="POST"
        )
        request.add_header("Content-Type", content_type)
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def _reading(self):
        return web.read_tasks.__globals__["Reading"](
            tasks=[
                web.read_tasks.__globals__["DocumentTask"](
                    action="cancel", subject="broadband", reason="router keeps dying", when="January"
                ),
                web.read_tasks.__globals__["DocumentTask"](
                    action="refund", subject="electricity bill", reason="charged twice", when=""
                ),
            ],
            job_id="job-1",
            status="completed",
            pages=1,
        )

    def test_a_photo_comes_back_as_tasks(self):
        with mock.patch.object(web, "read_photo", return_value=self._reading()):
            status, body = self._post(b"x" * 2000)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["tasks"]), 2)
        self.assertEqual(body["tasks"][0]["action"], "cancel")
        self.assertEqual(body["tasks"][0]["when"], "January")
        self.assertEqual(body["pages"], 1)

    def test_the_page_offers_the_photo_and_posts_it_to_the_photo_route(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/" % self.port, timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIn("Or send a photo of a handwritten list", page)
        self.assertIn("/api/photo", page)

    def test_a_file_that_is_not_a_photo_is_refused(self):
        status, body = self._post(b"x" * 2000, content_type="audio/webm")
        self.assertEqual(status, 415)
        self.assertIn("jpeg", body["error"])

    def test_a_huge_photo_is_refused_before_it_is_read(self):
        status, body = self._post(b"x" * (web.MAX_PHOTO_BYTES + 1))
        self.assertEqual(status, 413)
        self.assertIn("8 MB", body["error"])

    def test_an_empty_file_is_refused(self):
        status, body = self._post(b"")
        self.assertEqual(status, 400)

    def test_a_vision_failure_says_so_and_keeps_the_page(self):
        def broken(path):
            raise web.VisionError("Sarvam Vision could not read the page: too blurry (failed)")

        with mock.patch.object(web, "read_photo", side_effect=broken):
            status, body = self._post(b"x" * 2000)
        self.assertEqual(status, 200)
        self.assertIn("could not read that page", body["error"])

    def test_the_fourth_photo_in_the_window_is_refused(self):
        with mock.patch.object(web, "read_photo", return_value=self._reading()):
            for _ in range(3):
                status, _ = self._post(b"x" * 2000)
                self.assertEqual(status, 200)
            status, body = self._post(b"x" * 2000)
        self.assertEqual(status, 429)
        self.assertIn("three reads", body["error"])


class SurfaceTests(unittest.TestCase):
    """The first screen is one input and one answer, and it names no machinery."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        with urllib.request.urlopen("http://127.0.0.1:%d/" % cls.port, timeout=10) as response:
            cls.page = response.read().decode("utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_no_model_name_or_score_is_on_the_page(self):
        for word in ("Prism", "105B", "Sarvam", "Saaras", "Bulbul", "Vision", "confidence"):
            self.assertNotIn(word, self.page)

    def test_the_controls_are_named_for_a_screen_reader(self):
        self.assertIn('aria-label="Record your note"', self.page)
        self.assertIn('aria-label="Or try a sample note"', self.page)
        self.assertIn('aria-label="Or send a photo of a handwritten list"', self.page)

    def test_the_controls_have_real_states(self):
        for rule in ("button:hover", "button:active", "button:focus-visible", "button:disabled"):
            self.assertIn(rule, self.page)
        self.assertIn("#record.live", self.page)
        self.assertIn("#record.loading", self.page)

    def test_the_sample_is_a_corner_control_and_not_in_the_strip(self):
        strip = self.page.split('<footer class="strip">', 1)[1].split("</footer>", 1)[0]
        self.assertNotIn('id="sample"', strip)
        self.assertIn('id="sample"', self.page)
        self.assertIn('aria-label="Or try a sample note"', self.page)
        self.assertIn('href="/jobs"', self.page)
        self.assertIn('aria-label="Or send a photo of a handwritten list"', strip)

    def test_there_is_a_way_back_to_an_empty_page(self):
        self.assertIn("Start over", self.page)
        self.assertIn("function startOver", self.page)
        self.assertIn("againWrap", self.page)

    def test_no_gradient_and_no_glow(self):
        self.assertNotIn("gradient", self.page)
        self.assertNotIn("box-shadow", self.page)
