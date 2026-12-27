import os
import tempfile
import unittest

from kal.config import ConfigError
from kal.speech import SpeechError, Transcription, transcribe, trim_repeated_opening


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


class RepeatedOpeningTests(unittest.TestCase):
    """A recording that runs past its audio comes back with the first words again."""

    NOTE = ("Mera broadband kaam nahi kar raha router baar baar band ho jaata hai roz subah "
            "reset karna padta hai January ka bill bhi galat aaya hai Main Pune mein rehta hoon "
            "Mujhe yeh connection cancel karna hai Please mera account band kar dijiye")

    def test_the_looped_tail_is_cut_where_it_starts(self):
        text = self.NOTE + " Mera broadband kaam nahi kar raha router"
        self.assertEqual(trim_repeated_opening(text), self.NOTE)

    def test_a_note_without_a_repeat_is_left_alone(self):
        self.assertEqual(trim_repeated_opening(self.NOTE), self.NOTE)

    def test_a_short_note_is_left_alone(self):
        text = "kal subah 7 baje"
        self.assertEqual(trim_repeated_opening(text), text)

    def test_a_few_words_that_happen_to_match_are_left_alone(self):
        text = "Mera bill galat aaya hai January mein, please mera bill dekho"
        self.assertEqual(trim_repeated_opening(text), text)

    def test_the_repeat_is_cut_from_the_native_script_too(self):
        native = "मेरा ब्रॉडबैंड काम नहीं कर रहा, राउटर बंद हो जाता है, बिल गलत आया है, मेरा ब्रॉडबैंड काम नहीं कर रहा"
        self.assertEqual(trim_repeated_opening(native),
                         "मेरा ब्रॉडबैंड काम नहीं कर रहा, राउटर बंद हो जाता है, बिल गलत आया है")

    def test_the_pipeline_never_sees_the_repeat(self):
        """The cut happens in the transcription, before the goal and the points read it."""
        transport = fake_transport(200, {"transcript": self.NOTE + " Mera broadband kaam nahi kar raha router",
                                         "language_code": "hi-IN"})
        result = transcribe(self.audio_path(), api_key="k", transport=transport)
        self.assertEqual(result.text, self.NOTE)

    def audio_path(self):
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        handle.write(b"RIFFfakewavdata")
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name
