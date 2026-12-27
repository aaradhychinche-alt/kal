import base64
import json
import os
import tempfile
import unittest

from kal import languages
from kal.dialogue import build_messages, next_move
from kal.speech import transcribe
from kal.voice import VoiceError, speak

# The ten Indian languages the leaderboard claim rests on, in the order the table
# lists them. English is the eleventh language Kal handles end to end.
INDIAN = ["hi-IN", "bn-IN", "ta-IN", "te-IN", "kn-IN", "ml-IN", "mr-IN", "gu-IN", "pa-IN", "od-IN"]

# Every speaker bulbul:v3 accepts, from Sarvam's voice page. A speaker outside this
# list is rejected by the API with a 400, so the table must not invent one.
BULBUL_V3_SPEAKERS = {
    "shubh", "aditya", "rahul", "rohan", "amit", "dev", "ratan", "varun", "manan",
    "sumit", "kabir", "aayan", "ashutosh", "advait", "anand", "tarun", "sunny",
    "mani", "gokul", "vijay", "mohit", "rehan", "soham",
    "ritu", "priya", "neha", "pooja", "simran", "kavya", "ishita", "shreya",
    "roopa", "tanya", "shruti", "suhani", "kavitha", "rupali",
}

AUDIO = b"RIFFfakewavbytes"


def fake_speech(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append({"url": url, "headers": headers, "body_len": len(body)})
        return status, payload

    send.calls = calls
    return send


def fake_voice(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append(json.loads(body.decode("utf-8")))
        return status, payload

    send.calls = calls
    return send


def fake_chat(status, payload):
    calls = []

    def send(url, headers, body, content_type, timeout):
        calls.append(json.loads(body.decode("utf-8")))
        return status, payload

    send.calls = calls
    return send


class LanguageTableTests(unittest.TestCase):
    def test_the_ten_indian_languages_are_end_to_end(self):
        indian = [language.code for language in languages.END_TO_END if language.code != "en-IN"]
        self.assertEqual(indian, INDIAN)

    def test_english_is_end_to_end_too(self):
        self.assertTrue(languages.lookup("en-IN").end_to_end)

    def test_every_end_to_end_language_has_a_voice_bulbul_accepts(self):
        for language in languages.END_TO_END:
            self.assertIn(language.speaker, BULBUL_V3_SPEAKERS, language.code)
            self.assertEqual(languages.speaker_for(language.code), language.speaker)

    def test_heard_only_languages_are_read_but_not_spoken(self):
        self.assertEqual(len(languages.HEARD_ONLY), 12)
        for language in languages.HEARD_ONLY:
            self.assertTrue(language.listens, language.code)
            self.assertFalse(language.answers, language.code)
            self.assertFalse(language.speaks, language.code)
            self.assertFalse(language.end_to_end, language.code)
            self.assertEqual(languages.speaker_for(language.code), "", language.code)

    def test_codes_are_bcp47_and_unique(self):
        codes = [language.code for language in languages.END_TO_END + languages.HEARD_ONLY]
        self.assertEqual(len(codes), len(set(codes)))
        for code in codes:
            self.assertRegex(code, r"^[a-z]{2,3}-IN$")

    def test_odia_is_spelled_od_on_every_endpoint_kal_calls(self):
        self.assertEqual(languages.normalise("od-IN"), "od-IN")
        self.assertEqual(languages.normalise("or-IN"), "od-IN")
        self.assertEqual(languages.speaker_for("or-IN"), languages.speaker_for("od-IN"))

    def test_a_code_sarvam_did_not_send_is_not_guessed(self):
        self.assertEqual(languages.normalise("fr-FR"), "")
        self.assertIsNone(languages.lookup("fr-FR"))
        self.assertEqual(languages.speaker_for("fr-FR"), "")
        self.assertEqual(languages.describe("fr-FR"), "unsupported language (fr-FR)")

    def test_a_language_kal_cannot_speak_answers_in_the_fallback(self):
        speaking, fell_back = languages.answer_language("ur-IN")
        self.assertTrue(fell_back)
        self.assertEqual(speaking.code, languages.FALLBACK_CODE)

    def test_a_language_kal_can_speak_answers_in_itself(self):
        for code in INDIAN:
            speaking, fell_back = languages.answer_language(code)
            self.assertFalse(fell_back, code)
            self.assertEqual(speaking.code, code)

    def test_no_language_detected_still_answers(self):
        speaking, fell_back = languages.answer_language("")
        self.assertTrue(fell_back)
        self.assertEqual(speaking.code, languages.FALLBACK_CODE)


class EachLanguageEndToEndTests(unittest.TestCase):
    """One test per language: the code has to survive all three calls in a call.

    Saaras detects it, the 105B model is told to answer in it, and Bulbul speaks it
    with the voice Sarvam recommends for that language. Every check uses a stand-in
    transport, so the whole file runs without an API key and without spending a
    Sarvam credit.
    """

    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        handle.write(b"RIFFfakewavdata")
        handle.close()
        self.audio = handle.name

    def tearDown(self):
        os.unlink(self.audio)

    def test_language_survives_hearing_answering_and_speaking(self):
        for code in INDIAN:
            with self.subTest(language=code):
                language = languages.lookup(code)

                heard = transcribe(
                    self.audio,
                    api_key="test-key",
                    transport=fake_speech(200, {"transcript": "note", "language_code": code}),
                )
                self.assertEqual(languages.normalise(heard.language), code)

                voice = fake_voice(200, {"audios": [base64.b64encode(AUDIO).decode()]})
                spoken = speak(
                    "your line",
                    api_key="test-key",
                    language_code=heard.language,
                    transport=voice,
                )
                self.assertEqual(spoken.audio, AUDIO)
                self.assertEqual(voice.calls[0]["target_language_code"], code)
                self.assertEqual(voice.calls[0]["speaker"], language.speaker)

                chat = fake_chat(
                    200, {"choices": [{"message": {"content": "line"}}], "request_id": "r-1"}
                )
                reply = next_move(
                    "cancel the broadband",
                    api_key="test-key",
                    transport=chat,
                    language=heard.language,
                )
                self.assertEqual(reply.language, code)
                prompt = chat.calls[0]["messages"][-1]["content"]
                self.assertIn(language.name, prompt)

    def test_detection_is_what_picks_the_language(self):
        """The code Saaras returns, not the one we asked for, decides the answer."""
        for code in INDIAN:
            with self.subTest(language=code):
                heard = transcribe(
                    self.audio,
                    api_key="test-key",
                    transport=fake_speech(
                        200, {"transcript": "note", "language_code": code, "language_probability": 0.94}
                    ),
                )
                self.assertAlmostEqual(heard.language_probability, 0.94)
                speaking, fell_back = languages.answer_language(heard.language)
                self.assertEqual(speaking.code, code)
                self.assertFalse(fell_back)

    def test_a_heard_only_language_is_answered_in_hindi(self):
        heard = transcribe(
            self.audio,
            api_key="test-key",
            transport=fake_speech(200, {"transcript": "note", "language_code": "ur-IN"}),
        )
        speaking, fell_back = languages.answer_language(heard.language)
        self.assertTrue(fell_back)
        self.assertEqual(speaking.code, "hi-IN")

        chat = fake_chat(200, {"choices": [{"message": {"content": "line"}}]})
        reply = next_move("cancel the broadband", api_key="test-key", transport=chat, language=heard.language)
        self.assertEqual(reply.language, "hi-IN")
        prompt = chat.calls[0]["messages"][-1]["content"]
        self.assertIn("Urdu", prompt)
        self.assertIn("Hindi", prompt)

    def test_a_language_bulbul_cannot_speak_never_reaches_sarvam(self):
        voice = fake_voice(200, {"audios": []})
        with self.assertRaises(VoiceError) as caught:
            speak("line", api_key="test-key", language_code="as-IN", transport=voice)
        self.assertEqual(voice.calls, [])
        self.assertIn("Assamese", str(caught.exception))

    def test_an_unknown_language_is_refused_before_the_call(self):
        voice = fake_voice(200, {"audios": []})
        with self.assertRaises(VoiceError):
            speak("line", api_key="test-key", language_code="fr-FR", transport=voice)
        self.assertEqual(voice.calls, [])

    def test_the_prompt_asks_for_the_script_not_a_transliteration(self):
        messages = build_messages("cancel the broadband", language="ta-IN")
        instruction = messages[-1]["content"]
        self.assertIn("Tamil", instruction)
        self.assertIn("its own script", instruction)
        self.assertIn("not romanised", instruction)

    def test_without_a_language_the_note_decides_and_no_language_is_named(self):
        messages = build_messages("cancel the broadband")
        self.assertEqual(len(messages), 3)
        self.assertNotIn("speaks", messages[-1]["content"])
        self.assertIn("own script", messages[-1]["content"])


if __name__ == "__main__":
    unittest.main()
