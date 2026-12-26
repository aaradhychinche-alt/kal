# Kal

Kal makes the phone call you have been avoiding: it rings the call centre, sits through the Hindi IVR, argues your case, and comes back with the reference number.

Built for the Sarvam Year-End Hackathon 2026, Stop Procrastinating track. Uses Sarvam ASR, the 105B model, TTS and outbound telephony.

## Why

Some chores do not need thought, they need a phone call. Cancelling a broadband line, disputing a wrong charge, chasing an insurance claim: each one costs twenty minutes of IVR trees and hold music, in a language you may not want to argue in. So it sits there for weeks.

Kal takes the request the way you would say it out loud, works out what you actually want, makes the call, and comes back with what was agreed and the reference number to prove it.

## What runs today

Nothing dials a phone yet. This is the scaffold plus the ears.

- `kal/goal.py` turns a messy spoken request into an action, a subject, a reason and the months mentioned. Rule based, no API key needed.
- `kal/speech.py` sends an audio file to Sarvam's Saaras speech-to-text and returns the transcript, with the language Saaras heard and how sure it was.
- `kal/languages.py` is the one table of which languages Kal can hear, answer in and speak, and where the three models disagree. Nothing else hard-codes a language code.
- `kal/state.py` is the call state model: goal, stage, transcript turns, outcome, reference number.
- `kal/config.py` reads the Sarvam API key from the environment and fails with a clear message when it is missing.
- `kal/cli.py` is the entry point: text in, parsed goal out, or audio in, transcript then parsed goal out.
- `kal/web.py` serves a small page with one button: it plays the sample voice note, sends it to Saaras twice, and shows the goal it understood. `python3 -m kal.web`, then http://127.0.0.1:8000.
- `kal/translate.py` translates the reminder when the person asks to hear it in a language other than the one they left the note in.
- `kal/transliterate.py` moves a typed Roman note into the language's own script before anything reads it.
- `kal/vision.py` reads a photo or PDF of a handwritten list into one call goal per chore, through Sarvam Vision.
- `kal/clone.py` is the optional cloned voice for the reminder: create a saved voice from a short clip, speak with it, delete it.
- `kal/reminder.py` composes the line Kal says back: translated if needed, spoken in the language that was asked for.
- `tests/` covers the goal parser, the state model, the speech client, every language in the table, translation, transliteration, the Vision job loop and voice cloning, including the error paths.

105 tests pass. The speech, voice and dialogue tests use a stand-in transport, so they check the request we build and the errors we raise without spending a credit or uploading audio. One of them runs each of the ten Indian languages through all three models in a call.

## Sarvam products

Five products are wired in. Each one is there because a step of the call needs it, not to tick a list.

| Product | Endpoint | What Kal does with it | Live-tested |
| --- | --- | --- | --- |
| Saaras | `POST /speech-to-text` | hears the voice note, and detects its language | yes, all eleven languages |
| Sarvam 105B | `POST /v1/chat/completions` | decides what to say next, in the caller's language | no live call yet |
| Bulbul | `POST /text-to-speech` | speaks the reminder in the language it was asked for | yes, all eleven languages |
| Translate (mayura) | `POST /translate` | translates the reminder when the asked-for language differs from the note's | yes, Hindi to Tamil and English to Odia |
| Transliterate | `POST /transliterate` | moves a typed Roman note into its own script | yes, Roman Hindi and Roman Tamil |
| Sarvam Vision | `POST /doc-ai/v1/job/extract` | reads a photo of a handwritten list into chores | yes, one photographed list, three chores |
| Instant voice cloning | `POST /voices/create`, `POST /voices/clone` | an optional reminder voice made from a short clip | yes, created, spoken with, deleted |

Language identification is deliberately absent: Saaras already returns the language it heard, so a second product to say the same thing would be padding.

## Languages

A call goes through three Sarvam models, and they do not cover the same languages:

| Model | What it does | Languages |
| --- | --- | --- |
| Saaras | hears the voice note | 23: 22 Indian languages and English |
| Sarvam 105B | decides what to say | 11: ten Indian languages and English |
| Bulbul | speaks the reminder | 11: the same ten and English |

So ten Indian languages and English work end to end, and the other twelve Indian languages Saaras knows can be heard and read but not answered or spoken. The note's language is detected, not asked for: Saaras returns the code, and that code picks the voice and the language of the answer.

| Language | Code | Voice | Heard | Answered | Spoken |
| --- | --- | --- | --- | --- | --- |
| Hindi | `hi-IN` | `priya` | yes | yes | yes |
| Bengali | `bn-IN` | `roopa` | yes | yes | yes |
| Tamil | `ta-IN` | `ishita` | yes | yes | yes |
| Telugu | `te-IN` | `neha` | yes | yes | yes |
| Kannada | `kn-IN` | `neha` | yes | yes | yes |
| Malayalam | `ml-IN` | `pooja` | yes | yes | yes |
| Marathi | `mr-IN` | `ritu` | yes | yes | yes |
| Gujarati | `gu-IN` | `ritu` | yes | yes | yes |
| Punjabi | `pa-IN` | `roopa` | yes | yes | yes |
| Odia | `od-IN` | `ritu` | yes | yes | yes |
| English | `en-IN` | `ishita` | yes | yes | yes |
| Assamese | `as-IN` | — | yes | no | no |
| Urdu | `ur-IN` | — | yes | no | no |
| Nepali | `ne-IN` | — | yes | no | no |
| Konkani | `kok-IN` | — | yes | no | no |
| Kashmiri | `ks-IN` | — | yes | no | no |
| Sindhi | `sd-IN` | — | yes | no | no |
| Sanskrit | `sa-IN` | — | yes | no | no |
| Santali | `sat-IN` | — | yes | no | no |
| Manipuri | `mni-IN` | — | yes | no | no |
| Bodo | `brx-IN` | — | yes | no | no |
| Maithili | `mai-IN` | — | yes | no | no |
| Dogri | `doi-IN` | — | yes | no | no |

The voice column is the speaker Sarvam recommends for that language on `bulbul:v3`. This table is generated from `kal/languages.py`, which is also what the code asks, so the README cannot drift from what runs.

**What is not supported, and why.** Kal cannot hear or speak languages outside Sarvam's set, such as Spanish, French or Japanese: Saaras does not transcribe them, and there is no voice to speak the reminder in them. The voice models are Indian-language models. The twelve languages in the lower half of the table are the same limit in smaller form: the note can be read, but the reminder cannot be spoken, so Kal answers in Hindi and the call report marks the language as partial instead of claiming it.

**Verified live, not just from the docs.** On 27 December 2026 every language in the top half of the table was run through the real APIs: a short reminder spoken with Bulbul in that language and the voice in the table, then that audio fed back to Saaras. All eleven came back as the same language, with the voice accepted and audio returned: Hindi 79%, Marathi 82%, Tamil 96%, Telugu 85%, Odia 60%, Bengali 75%, Gujarati 92%, Kannada 90%, Malayalam 87%, Punjabi 95%, English 100%. No language sits in the end-to-end list on the strength of its documentation alone.

Odia is `od-IN` on all three endpoints Kal calls. Sarvam spells it `or-IN` on its realtime speech to text endpoint, so that spelling is accepted and mapped rather than treated as an unknown language.

## Setup

Python 3.9 or newer. No dependencies outside the standard library.

```bash
git clone https://github.com/aaradhychinche-alt/kal.git
cd kal
python3 -m unittest discover -v
```

## Use

Type a request:

```bash
python3 -m kal "cancel my broadband, the router keeps dying, I am not paying for January"
```

```
Action: cancel | About: broadband | Because: router dying | Months: january
Ready to call: yes
```

Or hand it a voice note and let Saaras do the listening:

```bash
export SARVAM_API_KEY=your-key-here
python3 -m kal --audio note.m4a
```

```
Heard: mera broadband band karna hai, router kharab hai
Language: Hindi (hi-IN) (97% sure)
Answering in: Hindi (hi-IN)
Action: cancel | About: broadband | Because: router kharab hai
Ready to call: yes
```

The language line comes from Saaras, not from a guess: leave the note in Tamil and the answer and the reminder are in Tamil. `--language ta-IN` overrides it, and a language Kal can read but not speak says so instead of quietly answering in Hindi.

Or photograph the list on the back of an envelope and let Sarvam Vision read it:

```bash
python3 -m kal --photo chores.jpg
```

```
Pages read: 1 | chores found: 3
 - Action: cancel | About: broadband | Because: router keeps dying | When: January
 - Action: refund | About: electricity bill | Because: charged twice
 - Action: reschedule | About: gas booking | When: 5 Feb
```

Ask for the reminder in a language of your choosing, which may be different from the note:

```bash
python3 -m kal "cancel my broadband, the router keeps dying" --reminder-language ta-IN --reminder-out reminder.wav
```

```
Reminder (Tamil (ta-IN)): கால் வைத்து ரத்து செய்ய கூறுவேன்...
Translated into it, so the words are not the note's own.
Audio: reminder.wav
```

Add `--json` for the parsed goal as JSON, or `--check-key` to confirm a key is set without making a call:

```bash
python3 -m kal "refund the wrong charge on my electricity bill" --json
python3 -m kal --audio note.m4a --check-key
```

Without a key, `--audio` stops with a plain message telling you where to get one. Nothing is uploaded and nothing crashes.

## Configuration

| Variable | Needed for | Notes |
| --- | --- | --- |
| `SARVAM_API_KEY` | `--audio`, and every later Sarvam call | Create one at https://indus.sarvam.ai |

Text-only parsing works without it.

## Layout

```
kal/
  __main__.py   python -m kal
  cli.py        argument parsing and output
  clone.py      optional cloned voice for the reminder
  config.py     environment settings
  goal.py       spoken request -> call goal
  languages.py  which languages work end to end, and which are heard only
  reminder.py   the line Kal says back, translated if asked
  translate.py  one line, another language
  transliterate.py  typed Roman note -> its own script
  vision.py     a photo of a list -> one goal per chore
  speech.py     audio -> text through Saaras
  state.py      one call: stages, turns, outcome, reference
tests/
  test_clone.py
  test_goal.py
  test_languages.py
  test_speech.py
  test_state.py
  test_translate.py
  test_transliterate.py
  test_vision.py
  test_voice.py
```

## Next

- Run one real voice note through Saaras and keep the transcript as a fixture, one per language.
- Wire the goal parser to Sarvam 105B for requests the rules miss.
- Outbound telephony, plus the loop that listens to the IVR, decides which key to press, and gets to a human.
- TTS for Kal's own side of the argument.
- A live link that shows one real call end to end.

## License

MIT. See LICENSE.
