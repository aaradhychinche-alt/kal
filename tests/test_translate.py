import base64
import json
import os
import unittest

from kal.config import ConfigError
from kal.reminder import speak_reminder
from kal.translate import TranslateError, build_payload, translate

AUDIO = b"RIFFfakereminder"


def fake(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append({"url": url, "headers": headers, "body": body, "content_type": content_type})
        return status, payload

    send.calls = calls
    return send


def sent_json(call):
    return json.loads(call["body"].decode("utf-8"))


class TranslateTests(unittest.TestCase):
    def test_a_line_comes_back_translated(self):
        transport = fake(200, {"translated_text": "नमस्ते", "source_language_code": "en-IN", "request_id": "r-1"})
        result = translate("Hello", "hi-IN", source_language_code="en-IN", api_key="k", transport=transport)
        self.assertEqual(result.text, "नमस्ते")
        self.assertEqual(result.target_language, "hi-IN")
        self.assertEqual(result.request_id, "r-1")

    def test_request_shape(self):
        transport = fake(200, {"translated_text": "வணக்கம்"})
        translate("Namaste", "ta-IN", source_language_code="hi-IN", api_key="test-key", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/translate")
        self.assertEqual(call["headers"]["api-subscription-key"], "test-key")
        payload = sent_json(call)
        self.assertEqual(payload["model"], "mayura:v1")
        self.assertEqual(payload["input"], "Namaste")
        self.assertEqual(payload["source_language_code"], "hi-IN")
        self.assertEqual(payload["target_language_code"], "ta-IN")
        self.assertEqual(payload["mode"], "formal")

    def test_source_language_can_be_detected(self):
        payload = build_payload("hello", "hi-IN")
        self.assertEqual(payload["source_language_code"], "auto")

    def test_odia_spelling_is_normalised(self):
        transport = fake(200, {"translated_text": "ନମସ୍କାର"})
        result = translate("Namaste", "or-IN", api_key="k", transport=transport)
        self.assertEqual(result.target_language, "od-IN")
        self.assertEqual(sent_json(transport.calls[0])["target_language_code"], "od-IN")

    def test_a_language_with_no_voice_is_refused_before_the_call(self):
        transport = fake(200, {"translated_text": "x"})
        with self.assertRaises(TranslateError) as caught:
            translate("hello", "ur-IN", api_key="k", transport=transport)
        self.assertEqual(transport.calls, [])
        self.assertIn("Urdu", str(caught.exception))

    def test_unknown_target_is_refused(self):
        with self.assertRaises(TranslateError):
            translate("hello", "fr-FR", api_key="k", transport=fake(200, {}))

    def test_empty_text_is_refused(self):
        with self.assertRaises(TranslateError):
            translate("   ", "hi-IN", api_key="k", transport=fake(200, {}))

    def test_api_error_is_reported(self):
        transport = fake(429, {"message": "rate limited"})
        with self.assertRaises(TranslateError) as caught:
            translate("hello", "hi-IN", api_key="k", transport=transport)
        self.assertIn("429", str(caught.exception))

    def test_empty_answer_is_an_error(self):
        with self.assertRaises(TranslateError):
            translate("hello", "hi-IN", api_key="k", transport=fake(200, {"translated_text": " "}))

    def test_missing_key_raises_config_error(self):
        saved = os.environ.pop("SARVAM_API_KEY", None)
        try:
            with self.assertRaises(ConfigError):
                translate("hello", "hi-IN", transport=fake(200, {}))
        finally:
            if saved is not None:
                os.environ["SARVAM_API_KEY"] = saved


class ReminderTests(unittest.TestCase):
    def voice(self):
        return fake(200, {"audios": [base64.b64encode(AUDIO).decode()]})

    def test_same_language_needs_no_translation(self):
        voice = self.voice()
        translation = fake(200, {"translated_text": "should not be called"})
        reminder = speak_reminder(
            "Action: cancel", text_language="en-IN", reminder_language="en-IN",
            api_key="k", translate_transport=translation, voice_transport=voice,
        )
        self.assertFalse(reminder.translated)
        self.assertEqual(translation.calls, [])
        self.assertEqual(reminder.audio, AUDIO)
        self.assertEqual(sent_json(voice.calls[0])["target_language_code"], "en-IN")

    def test_a_different_language_is_translated_then_spoken(self):
        voice = self.voice()
        translation = fake(200, {"translated_text": "ரத்து செய்"})
        reminder = speak_reminder(
            "Action: cancel", text_language="en-IN", reminder_language="ta-IN",
            api_key="k", translate_transport=translation, voice_transport=voice,
        )
        self.assertTrue(reminder.translated)
        self.assertEqual(reminder.language, "ta-IN")
        self.assertEqual(reminder.text, "ரத்து செய்")
        self.assertEqual(sent_json(translation.calls[0])["target_language_code"], "ta-IN")
        self.assertEqual(sent_json(voice.calls[0])["text"], "ரத்து செய்")
        self.assertEqual(sent_json(voice.calls[0])["speaker"], "ishita")

    def test_without_a_choice_the_line_is_spoken_as_it_is(self):
        voice = self.voice()
        translation = fake(200, {"translated_text": "should not be called"})
        reminder = speak_reminder(
            "ரத்து செய்", text_language="ta-IN",
            api_key="k", translate_transport=translation, voice_transport=voice,
        )
        self.assertEqual(reminder.language, "ta-IN")
        self.assertFalse(reminder.translated)
        self.assertEqual(translation.calls, [])

    def test_a_heard_only_language_falls_back_for_the_reminder(self):
        voice = self.voice()
        translation = fake(200, {"translated_text": "रद्द करें"})
        reminder = speak_reminder(
            "Action: cancel", text_language="ur-IN",
            api_key="k", translate_transport=translation, voice_transport=voice,
        )
        self.assertTrue(reminder.fell_back)
        self.assertEqual(reminder.language, "hi-IN")

    def test_the_audio_can_be_saved(self):
        reminder = speak_reminder(
            "Action: cancel", text_language="en-IN",
            api_key="k", translate_transport=fake(200, {}), voice_transport=self.voice(),
        )
        path = "/tmp/kal-reminder-test.wav"
        try:
            reminder.save(path)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), AUDIO)
        finally:
            if os.path.exists(path):
                os.unlink(path)


if __name__ == "__main__":
    unittest.main()
