import json
import os
import unittest

from kal.config import ConfigError
from kal.transliterate import (
    TransliterateError,
    build_payload,
    is_roman,
    needs_transliteration,
    to_native,
)


def fake(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append({"url": url, "headers": headers, "body": body, "content_type": content_type})
        return status, payload

    send.calls = calls
    return send


class TransliterateTests(unittest.TestCase):
    def test_a_roman_note_comes_back_in_the_language_script(self):
        transport = fake(200, {"transliterated_text": "कल सुबह 7 बजे", "source_language_code": "en-IN"})
        result = to_native("kal subah 7 baje", "hi-IN", api_key="k", transport=transport)
        self.assertEqual(result.text, "कल सुबह 7 बजे")
        self.assertEqual(result.target_language, "hi-IN")

    def test_request_shape(self):
        transport = fake(200, {"transliterated_text": "नमस्ते"})
        to_native("namaste", "hi-IN", api_key="test-key", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.sarvam.ai/transliterate")
        self.assertEqual(call["headers"]["api-subscription-key"], "test-key")
        payload = json.loads(call["body"].decode("utf-8"))
        self.assertEqual(payload["input"], "namaste")
        self.assertEqual(payload["source_language_code"], "en-IN")
        self.assertEqual(payload["target_language_code"], "hi-IN")

    def test_spoken_form_can_be_asked_for(self):
        payload = build_payload("kal 7 baje", "hi-IN", spoken_form=True)
        self.assertTrue(payload["spoken_form"])

    def test_roman_detection(self):
        self.assertTrue(is_roman("kal subah broadband band karo"))
        self.assertFalse(is_roman("कल सुबह ब्रॉडबैंड बंद करो"))
        self.assertFalse(is_roman("நாளை போன் செய்கிறேன்"))

    def test_a_typed_roman_note_needs_it_and_a_native_one_does_not(self):
        self.assertTrue(needs_transliteration("kal subah call karo", "hi-IN"))
        self.assertFalse(needs_transliteration("कल सुबह फोन करो", "hi-IN"))
        self.assertFalse(needs_transliteration("call the broadband office", "en-IN"))
        self.assertFalse(needs_transliteration("kal subah call karo", "fr-FR"))
        self.assertFalse(needs_transliteration("", "hi-IN"))

    def test_odia_spelling_is_normalised(self):
        transport = fake(200, {"transliterated_text": "ନମସ୍କାର"})
        result = to_native("namaskar", "or-IN", api_key="k", transport=transport)
        self.assertEqual(result.target_language, "od-IN")

    def test_unknown_language_is_refused(self):
        with self.assertRaises(TransliterateError):
            to_native("namaste", "fr-FR", api_key="k", transport=fake(200, {}))

    def test_empty_text_is_refused(self):
        with self.assertRaises(TransliterateError):
            to_native("   ", "hi-IN", api_key="k", transport=fake(200, {}))

    def test_api_error_is_reported(self):
        with self.assertRaises(TransliterateError) as caught:
            to_native("namaste", "hi-IN", api_key="k", transport=fake(422, {"message": "bad input"}))
        self.assertIn("422", str(caught.exception))

    def test_empty_answer_is_an_error(self):
        with self.assertRaises(TransliterateError):
            to_native("namaste", "hi-IN", api_key="k", transport=fake(200, {"transliterated_text": ""}))

    def test_missing_key_raises_config_error(self):
        saved = os.environ.pop("SARVAM_API_KEY", None)
        try:
            with self.assertRaises(ConfigError):
                to_native("namaste", "hi-IN", transport=fake(200, {}))
        finally:
            if saved is not None:
                os.environ["SARVAM_API_KEY"] = saved


if __name__ == "__main__":
    unittest.main()
