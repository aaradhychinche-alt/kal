import base64
import json
import os
import tempfile
import unittest

from kal.config import ConfigError
from kal.voice import VoiceError, build_payload, speak

AUDIO = b"RIFFfakewavbytes"


def fake_transport(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append({"url": url, "headers": headers, "body": body, "content_type": content_type})
        return status, payload

    send.calls = calls
    return send


class VoiceTests(unittest.TestCase):
    def test_audio_is_decoded(self):
        transport = fake_transport(200, {"audios": [base64.b64encode(AUDIO).decode()], "request_id": "r-9"})
        spoken = speak("Aapka kaam ho jayega.", api_key="test-key", transport=transport)
        self.assertEqual(spoken.audio, AUDIO)
        self.assertEqual(spoken.request_id, "r-9")
        self.assertEqual(spoken.mime_type, "audio/wav")

    def test_several_chunks_are_joined(self):
        half = len(AUDIO) // 2
        chunks = [base64.b64encode(AUDIO[:half]).decode(), base64.b64encode(AUDIO[half:]).decode()]
        transport = fake_transport(200, {"audios": chunks})
        spoken = speak("hello", api_key="k", transport=transport)
        self.assertEqual(spoken.audio, AUDIO)

    def test_request_shape(self):
        transport = fake_transport(200, {"audios": [base64.b64encode(AUDIO).decode()]})
        speak("Namaste", api_key="test-key", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/text-to-speech")
        self.assertEqual(call["headers"]["api-subscription-key"], "test-key")
        payload = json.loads(call["body"].decode())
        self.assertEqual(payload["text"], "Namaste")
        self.assertEqual(payload["model"], "bulbul:v3")
        self.assertEqual(payload["target_language_code"], "hi-IN")
        self.assertTrue(payload["speaker"])

    def test_payload_can_ask_for_another_language(self):
        payload = build_payload("hello", language_code="en-IN", speaker="arvind")
        self.assertEqual(payload["target_language_code"], "en-IN")
        self.assertEqual(payload["speaker"], "arvind")

    def test_save_writes_the_bytes(self):
        transport = fake_transport(200, {"audios": [base64.b64encode(AUDIO).decode()]})
        spoken = speak("hi", api_key="k", transport=transport)
        path = tempfile.mktemp(suffix=".wav")
        try:
            spoken.save(path)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), AUDIO)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_empty_text_is_refused(self):
        with self.assertRaises(VoiceError):
            speak("   ", api_key="k", transport=fake_transport(200, {}))

    def test_missing_key_raises_config_error(self):
        saved = os.environ.pop("SARVAM_API_KEY", None)
        try:
            with self.assertRaises(ConfigError):
                speak("hi", transport=fake_transport(200, {}))
        finally:
            if saved is not None:
                os.environ["SARVAM_API_KEY"] = saved

    def test_api_error_is_reported(self):
        transport = fake_transport(429, {"message": "rate limited"})
        with self.assertRaises(VoiceError) as caught:
            speak("hi", api_key="k", transport=transport)
        self.assertIn("429", str(caught.exception))

    def test_no_audio_in_answer_is_an_error(self):
        with self.assertRaises(VoiceError):
            speak("hi", api_key="k", transport=fake_transport(200, {"audios": []}))


if __name__ == "__main__":
    unittest.main()
