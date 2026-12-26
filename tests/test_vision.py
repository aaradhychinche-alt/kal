import json
import os
import tempfile
import unittest

from kal.config import ConfigError
from kal.vision import TASK_SCHEMA, VisionError, read_tasks, submit

TASKS = {
    "tasks": [
        {"action": "cancel", "subject": "broadband", "reason": "router keeps dying", "when": "January"},
        {"action": "refund", "subject": "electricity bill", "reason": "charged twice", "when": ""},
    ]
}


def fake_sequence(responses):
    """Stand in for the network: one canned answer per call, in order."""
    calls = []
    remaining = list(responses)

    def send(url, headers, body, content_type, timeout):
        calls.append({"url": url, "headers": headers, "body": body, "content_type": content_type})
        if not remaining:
            raise AssertionError("more calls than answers: " + url)
        return remaining.pop(0)

    send.calls = calls
    return send


class VisionTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        handle.write(b"\xff\xd8fakejpegbytes")
        handle.close()
        self.photo = handle.name

    def tearDown(self):
        os.unlink(self.photo)

    def test_a_page_is_read_into_tasks(self):
        transport = fake_sequence(
            [
                (201, {"job_id": "job-1", "status": "pending"}),
                (200, {"status": "completed", "usage": {"pages_processed": 1, "pages_total": 1}}),
                (200, {"result": TASKS, "annotations": {}}),
            ]
        )
        reading = read_tasks(self.photo, api_key="k", transport=transport, sleep=lambda seconds: None)
        self.assertEqual(reading.status, "completed")
        self.assertEqual(reading.pages, 1)
        self.assertEqual(len(reading.tasks), 2)
        self.assertEqual(reading.tasks[0].action, "cancel")
        self.assertEqual(reading.tasks[0].subject, "broadband")
        self.assertEqual(reading.tasks[0].when, "January")
        self.assertEqual(reading.tasks[1].subject, "electricity bill")

    def test_submit_sends_the_schema_the_language_and_the_file(self):
        transport = fake_sequence([(201, {"job_id": "job-1", "status": "pending"})])
        job_id, _ = submit(self.photo, api_key="test-key", transport=transport)
        self.assertEqual(job_id, "job-1")
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/doc-ai/v1/job/extract")
        self.assertEqual(call["headers"]["api-subscription-key"], "test-key")
        self.assertIn("multipart/form-data", call["content_type"])
        body = call["body"]
        self.assertIn(b'name="schema"', body)
        self.assertIn(b"sarvam-vision-v1", body)
        self.assertIn(b'name="language"', body)
        self.assertIn(b"\xff\xd8fakejpegbytes", body)
        self.assertEqual(json.loads(TASK_SCHEMA)["properties"]["tasks"]["type"], "array")

    def test_the_poll_waits_for_the_job_to_settle(self):
        transport = fake_sequence(
            [
                (201, {"job_id": "job-1", "status": "pending"}),
                (200, {"status": "running"}),
                (200, {"status": "running"}),
                (200, {"status": "partially_completed", "usage": {"pages_processed": 2}}),
                (200, {"result": TASKS}),
            ]
        )
        sleeps = []
        reading = read_tasks(self.photo, api_key="k", transport=transport, sleep=sleeps.append)
        self.assertEqual(reading.status, "partially_completed")
        self.assertEqual(reading.pages, 2)
        self.assertEqual(len(sleeps), 3)
        self.assertTrue(transport.calls[1]["url"].endswith("/job-1/status"))
        self.assertTrue(transport.calls[-1]["url"].endswith("/job-1/results"))

    def test_a_failed_job_is_an_error_not_an_empty_page(self):
        transport = fake_sequence(
            [
                (201, {"job_id": "job-1", "status": "pending"}),
                (200, {"status": "failed", "message": "unreadable scan"}),
            ]
        )
        with self.assertRaises(VisionError) as caught:
            read_tasks(self.photo, api_key="k", transport=transport, sleep=lambda seconds: None)
        self.assertIn("unreadable scan", str(caught.exception))

    def test_a_rejected_job_is_an_error(self):
        transport = fake_sequence(
            [(201, {"job_id": "job-1", "status": "pending"}), (200, {"status": "rejected"})]
        )
        with self.assertRaises(VisionError):
            read_tasks(self.photo, api_key="k", transport=transport, sleep=lambda seconds: None)

    def test_a_job_that_never_settles_times_out(self):
        transport = fake_sequence([(201, {"job_id": "job-1", "status": "pending"})] + [(200, {"status": "running"})] * 5)
        with self.assertRaises(VisionError) as caught:
            read_tasks(self.photo, api_key="k", transport=transport, poll_seconds=10, max_wait=30, sleep=lambda s: None)
        self.assertIn("still reading", str(caught.exception))

    def test_an_empty_page_is_an_empty_list_not_a_failure(self):
        transport = fake_sequence(
            [
                (201, {"job_id": "job-1", "status": "pending"}),
                (200, {"status": "completed"}),
                (200, {"result": {"tasks": []}}),
            ]
        )
        reading = read_tasks(self.photo, api_key="k", transport=transport, sleep=lambda s: None)
        self.assertEqual(reading.tasks, [])

    def test_a_missing_file_is_refused(self):
        with self.assertRaises(VisionError):
            submit("/nonexistent/photo.jpg", api_key="k", transport=fake_sequence([]))

    def test_a_refused_submit_is_reported(self):
        transport = fake_sequence([(422, {"message": "unsupported format"})])
        with self.assertRaises(VisionError) as caught:
            submit(self.photo, api_key="k", transport=transport)
        self.assertIn("422", str(caught.exception))
        self.assertIn("unsupported format", str(caught.exception))

    def test_a_submit_without_a_job_id_is_an_error(self):
        with self.assertRaises(VisionError):
            submit(self.photo, api_key="k", transport=fake_sequence([(201, {"status": "pending"})]))

    def test_missing_key_raises_config_error(self):
        saved = os.environ.pop("SARVAM_API_KEY", None)
        try:
            with self.assertRaises(ConfigError):
                submit(self.photo, transport=fake_sequence([]))
        finally:
            if saved is not None:
                os.environ["SARVAM_API_KEY"] = saved


if __name__ == "__main__":
    unittest.main()
