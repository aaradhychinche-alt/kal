import os
import tempfile
import unittest

from kal.config import ConfigError
from kal.speech import SpeechError, Transcription, transcribe


def fake_transport(status, payload):
    """Stand in for the network: records the call, returns a canned answer."""

    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append(
            {
                "url": url,
                "headers": headers,
                "body_len": len(body),
                "content_type": content_type,
                "timeout": timeout,
            }
        )
        return status, payload

    send.calls = calls
    return send


class TranscribeTests(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        handle.write(b"RIFFfakewavdata")
        handle.close()
        self.audio = handle.name

    def tearDown(self):
        os.unlink(self.audio)

    def test_transcript_is_returned(self):
        transport = fake_transport(200, {"transcript": "broadband band karna hai", "language_code": "hi-IN"})
        result = transcribe(self.audio, api_key="test-key", transport=transport)
        self.assertIsInstance(result, Transcription)
        self.assertEqual(result.text, "broadband band karna hai")
        self.assertEqual(result.language, "hi-IN")
        self.assertFalse(result.is_empty())

    def test_key_is_sent_in_the_expected_header(self):
        transport = fake_transport(200, {"transcript": "ok"})
        transcribe(self.audio, api_key="test-key", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/speech-to-text")
        self.assertEqual(call["headers"]["api-subscription-key"], "test-key")
        self.assertIn("multipart/form-data", call["content_type"])

    def test_audio_bytes_are_sent(self):
        transport = fake_transport(200, {"transcript": "ok"})
        transcribe(self.audio, api_key="test-key", transport=transport)
        self.assertGreater(transport.calls[0]["body_len"], len(b"RIFFfakewavdata"))

    def test_missing_key_raises_config_error(self):
        saved = os.environ.pop("SARVAM_API_KEY", None)
        try:
            with self.assertRaises(ConfigError):
                transcribe(self.audio, transport=fake_transport(200, {"transcript": "x"}))
        finally:
            if saved is not None:
                os.environ["SARVAM_API_KEY"] = saved

    def test_missing_file_raises_speech_error(self):
        with self.assertRaises(SpeechError):
            transcribe("/nonexistent/audio.wav", api_key="test-key")

    def test_api_error_is_reported_with_status(self):
        transport = fake_transport(403, {"message": "invalid api key"})
        with self.assertRaises(SpeechError) as caught:
            transcribe(self.audio, api_key="bad", transport=transport)
        self.assertIn("403", str(caught.exception))
        self.assertIn("invalid api key", str(caught.exception))

    def test_empty_transcript_is_marked_empty(self):
        transport = fake_transport(200, {"transcript": "   "})
        result = transcribe(self.audio, api_key="test-key", transport=transport)
        self.assertTrue(result.is_empty())


if __name__ == "__main__":
    unittest.main()
