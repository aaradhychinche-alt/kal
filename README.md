# Kal

Kal makes the phone call you have been avoiding: it rings the call centre, sits through the Hindi IVR, argues your case, and comes back with the reference number.

Built for the Sarvam Year-End Hackathon 2026, Stop Procrastinating track. Uses Sarvam ASR, the 105B model, TTS and outbound telephony.

## Why

Some chores do not need thought, they need a phone call. Cancelling a broadband line, disputing a wrong charge, chasing an insurance claim: each one costs twenty minutes of IVR trees and hold music, in a language you may not want to argue in. So it sits there for weeks.

Kal takes the request the way you would say it out loud, works out what you actually want, makes the call, and comes back with what was agreed and the reference number to prove it.

## What runs today

Nothing dials a phone yet. This is the scaffold plus the ears.

- `kal/goal.py` turns a messy spoken request into an action, a subject, a reason and the months mentioned. Rule based, no API key needed.
- `kal/speech.py` sends an audio file to Sarvam's Saaras speech-to-text and returns the transcript. This is the one piece that talks to Sarvam, and it is the only piece that needs the key.
- `kal/state.py` is the call state model: goal, stage, transcript turns, outcome, reference number.
- `kal/config.py` reads the Sarvam API key from the environment and fails with a clear message when it is missing.
- `kal/cli.py` is the entry point: text in, parsed goal out, or audio in, transcript then parsed goal out.
- `kal/web.py` serves a small page with one button: it plays the sample voice note, sends it to Saaras twice, and shows the goal it understood. `python3 -m kal.web`, then http://127.0.0.1:8000.
- `tests/` covers the goal parser, the state model and the speech client, including the error paths.

24 tests pass. The speech tests use a stand-in transport, so they check the request we build and the errors we raise without spending a credit or uploading audio.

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
Action: cancel | About: broadband | Because: router kharab hai
Ready to call: yes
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
  config.py     environment settings
  goal.py       spoken request -> call goal
  speech.py     audio -> text through Saaras
  state.py      one call: stages, turns, outcome, reference
tests/
  test_goal.py
  test_speech.py
  test_state.py
```

## Next

- Run one real voice note through Saaras and keep the transcript as a fixture.
- Wire the goal parser to Sarvam 105B for requests the rules miss.
- Outbound telephony, plus the loop that listens to the IVR, decides which key to press, and gets to a human.
- TTS for Kal's own side of the argument.
- A live link that shows one real call end to end.

## License

MIT. See LICENSE.
