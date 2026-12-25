# Kal

Kal makes the phone call you have been avoiding: it rings the call centre, sits through the Hindi IVR, argues your case, and comes back with the reference number.

Built for the Sarvam Year-End Hackathon 2026, Stop Procrastinating track. Uses Sarvam ASR, the 105B model, TTS and outbound telephony.

## Why

Some chores do not need thought, they need a phone call. Cancelling a broadband line, disputing a wrong charge, chasing an insurance claim: each one costs twenty minutes of IVR trees and hold music, in a language you may not want to argue in. So it sits there for weeks.

Kal takes the request the way you would say it out loud, works out what you actually want, makes the call, and comes back with what was agreed and the reference number to prove it.

## What works today

This is the scaffold. Nothing dials a phone yet.

- `kal/config.py` reads the Sarvam API key from the environment and fails with a clear message when it is missing.
- `kal/state.py` is the call state model: goal, stage, transcript turns, outcome, reference number.
- `kal/goal.py` turns a messy spoken request into an action, a subject, a reason and the months mentioned. Rule based, no API key needed.
- `kal/cli.py` is the entry point. It prints the parsed goal.
- `tests/` covers the state model and the goal parser.

## Setup

Python 3.9 or newer. No dependencies outside the standard library yet.

```bash
git clone https://github.com/aaradhychinche-alt/kal.git
cd kal
python3 -m unittest discover -v
```

## Use

```bash
python3 -m kal "cancel my broadband, the router keeps dying, I am not paying for January"
```

```
Action: cancel | About: broadband | Because: router dying | Months: january
Ready to call: yes
```

Add `--json` for the parsed goal as JSON, or `--check-key` to also confirm a Sarvam key is set:

```bash
python3 -m kal "refund the wrong charge on my electricity bill" --json
python3 -m kal "cancel my broadband" --check-key
```

## Configuration

| Variable | Needed for | Notes |
| --- | --- | --- |
| `SARVAM_API_KEY` | Every Sarvam call | Create one at https://indus.sarvam.ai |

Without it the CLI still parses goals, and says plainly that it cannot speak to Sarvam yet.

## Layout

```
kal/
  __main__.py   python -m kal
  cli.py        argument parsing and output
  config.py     environment settings
  goal.py       spoken request -> call goal
  state.py      one call: stages, turns, outcome, reference
tests/
  test_goal.py
  test_state.py
```

## Next

- Wire the goal parser to Sarvam 105B for requests the rules miss.
- Speech to text for the voice note, speech to text for the IVR, TTS for Kal's side of the conversation.
- Outbound telephony and the IVR navigation loop.
- A live link that shows one real call end to end.

## License

MIT. See LICENSE.
