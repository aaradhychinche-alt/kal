import base64
import json
import os
import tempfile
import unittest

from kal.clone import CloneError, create_voice, delete_voice, speak_as
from kal.config import ConfigError

AUDIO = b"RIFFclonebytes"


def fake(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append({"url": url, "headers": headers, "body": body, "content_type": content_type})
        return status, payload

    send.calls = calls
    return send


class CreateVoiceTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        handle.write(b"RIFFreferencetclip")
        handle.close()
        self.clip = handle.name

    def tearDown(self):
        os.unlink(self.clip)

    def test_a_voice_comes_back_with_an_id(self):
        transport = fake(
            201,
            {"status": "success", "data": {"voice_id": "svc-1", "status": "saved", "reference_text": "hello"}},
        )
        voice = create_voice(self.clip, "aaradhy", "hi-IN", api_key="k", transport=transport)
        self.assertEqual(voice.voice_id, "svc-1")
        self.assertEqual(voice.reference_text, "hello")
        self.assertEqual(voice.language, "hi-IN")

    def test_the_reference_clip_and_the_name_are_sent(self):
        transport = fake(201, {"data": {"voice_id": "svc-1"}})
        create_voice(self.clip, "aaradhy", "or-IN", api_key="test-key", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/voices/create")
        self.assertEqual(call["headers"]["api-subscription-key"], "test-key")
        self.assertIn(b'name="name"', call["body"])
        self.assertIn(b"aaradhy", call["body"])
        self.assertIn(b'name="language"', call["body"])
        self.assertIn(b"od-IN", call["body"])
        self.assertIn(b"RIFFreferencetclip", call["body"])

    def test_a_nameless_voice_is_refused(self):
        with self.assertRaises(CloneError):
            create_voice(self.clip, "  ", "hi-IN", api_key="k", transport=fake(201, {}))

    def test_an_unknown_language_is_refused(self):
        with self.assertRaises(CloneError):
            create_voice(self.clip, "aaradhy", "fr-FR", api_key="k", transport=fake(201, {}))

    def test_a_quality_failure_is_reported(self):
        transport = fake(422, {"failure_reasons": "clip too short", "failed_checks": ["duration"]})
        with self.assertRaises(CloneError) as caught:
            create_voice(self.clip, "aaradhy", "hi-IN", api_key="k", transport=transport)
        self.assertIn("422", str(caught.exception))

    def test_a_tier_limit_is_reported(self):
        with self.assertRaises(CloneError) as caught:
            create_voice(self.clip, "aaradhy", "hi-IN", api_key="k", transport=fake(403, {"message": "TIER_LIMIT_REACHED"}))
        self.assertIn("403", str(caught.exception))

    def test_a_voice_without_an_id_is_an_error(self):
        with self.assertRaises(CloneError):
            create_voice(self.clip, "aaradhy", "hi-IN", api_key="k", transport=fake(201, {"data": {}}))

    def test_missing_key_raises_config_error(self):
        saved = os.environ.pop("SARVAM_API_KEY", None)
        try:
            with self.assertRaises(ConfigError):
                create_voice(self.clip, "aaradhy", "hi-IN", transport=fake(201, {}))
        finally:
            if saved is not None:
                os.environ["SARVAM_API_KEY"] = saved


class SpeakAsTests(unittest.TestCase):
    def test_audio_comes_back(self):
        transport = fake(200, {"audio_b64": base64.b64encode(AUDIO).decode()})
        spoken = speak_as("svc-1", "नमस्ते", "hi-IN", api_key="k", transport=transport)
        self.assertEqual(spoken.audio, AUDIO)
        self.assertEqual(spoken.voice_id, "svc-1")

    def test_request_shape_is_a_multipart_form(self):
        transport = fake(200, {"audio_b64": base64.b64encode(AUDIO).decode()})
        speak_as("svc-1", "வணக்கம்", "ta-IN", api_key="test-key", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/voices/clone")
        self.assertIn("multipart/form-data", call["content_type"])
        body = call["body"]
        self.assertIn(b"svc-1", body)
        self.assertIn(b'name="text"', body)
        self.assertIn("வணக்கம்".encode("utf-8"), body)
        self.assertIn(b"ta-IN", body)

    def test_no_audio_is_an_error(self):
        with self.assertRaises(CloneError):
            speak_as("svc-1", "hi", "hi-IN", api_key="k", transport=fake(200, {"audio_b64": ""}))

    def test_no_voice_id_is_refused(self):
        with self.assertRaises(CloneError):
            speak_as("", "hi", "hi-IN", api_key="k", transport=fake(200, {}))

    def test_unknown_language_is_refused(self):
        with self.assertRaises(CloneError):
            speak_as("svc-1", "hi", "fr-FR", api_key="k", transport=fake(200, {}))


class DeleteVoiceTests(unittest.TestCase):
    def test_a_voice_is_deleted_by_id(self):
        calls = []

        def send(url, headers, timeout):
            calls.append({"url": url, "headers": headers})
            return 200, {"status": "success"}

        self.assertTrue(delete_voice("svc-1", api_key="test-key", transport=send))
        self.assertEqual(calls[0]["url"], "https://api.sarvam.ai/voices/delete/svc-1")
        self.assertEqual(calls[0]["headers"]["api-subscription-key"], "test-key")

    def test_a_refused_delete_is_reported(self):
        with self.assertRaises(CloneError):
            delete_voice("svc-1", api_key="k", transport=lambda url, headers, timeout: (404, {"message": "no such voice"}))

    def test_no_id_is_refused(self):
        with self.assertRaises(CloneError):
            delete_voice("", api_key="k", transport=lambda url, headers, timeout: (200, {}))


if __name__ == "__main__":
    unittest.main()
