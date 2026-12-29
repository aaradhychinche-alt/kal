# Kal

Kal makes the phone call you have been avoiding. It hears a voice note, works out what you actually want, gets through the phone menu, argues the case with a human, and comes back with the reference number.

Built for the Sarvam Year-End Hackathon 2026, Stop Procrastinating track.

## The problem

Cancelling a broadband line, disputing a wrong bill, chasing an insurance claim: each one is twenty minutes of Hindi IVR, hold music and a script you have to remember in a language you may not want to argue in. So it sits for weeks, and the bill keeps coming. Kal takes the request the way you would say it out loud, makes the call, and comes back with what was agreed and the number that proves it.

## What it does, step by step

1. **You speak the request.** A voice note in Hindi, Hinglish, English or any of the ten Indian languages Sarvam covers. Or you photograph a handwritten list of chores.
2. **Saaras transcribes it** and tells Kal which language it heard, and how sure it is.
3. **Prism decides whether it deserves a call at all.** It returns a probability for "callable" and for each of six actions, so a reminder or a question is dropped before any money is spent.
4. **The 105B reads every point the person made**, one short English sentence each, in the order they said them. Nothing is merged, because merging is what loses the wrong bill or the overcharge.
5. **The goal parser shapes the call**: an action, a subject, a reason, the months mentioned.
6. **A Sarvam voice agent makes the call.** It says why it is calling in one sentence, listens to the menu, asks for a person, states the request, raises every point, refuses to be fobbed off with "call back later" more than once, asks for the reference number, and repeats back what was agreed.
7. **The outcome comes back to the page**: what was agreed and the reference number.

## What works today, and what does not

Working, and run against the real APIs:

- The page: record a note, read the transcript, see the ask and every point. It runs the same pipeline as the CLI.
- The note pipeline: Saaras, Prism, the 105B points list, the goal parser, all live on real notes.
- Photo to chores: a handwritten list read by Sarvam Vision into one line per chore.
- The reminder: spoken with Bulbul in whichever of the eleven languages was asked for.
- The IVR decision layer: real Prism calls on transcribed menus, including the case where the right move is to press nothing.
- The voice agent itself: built and committed in the Sarvam Voice Agents workspace as `Kal Caller`, version 3, with its instruction, greeting, voice and guardrails in place.
- The call button, with no line behind it: pressing Place the call shows the call instead of an error. The script the agent would speak is built from that note's own ask (a broadband cancellation and a stuck insurance claim get different questions), in order from the opening line to the close for a reference number, labelled on the page as a dry run, and repeated on the job on Calls. Nothing is dialled and no result is invented.

Not working, or not proven:

- **The call cannot be placed.** There is no telephony connection and no phone number on the account, so the dial in `kal/agents.py` is wired to the documented endpoint and has never run. Everything up to the dial is live; the dial is the one step that needs a line. The button says so and shows the script it would speak (see above); a real call needs a phone line first.
- **No live IVR has been heard.** The IVR logic is tested against menus transcribed from a published listing of a real helpline, not against a recording.
- **No real person has spoken into the microphone.** The recording path was run in Chrome with a synthetic audio device fed a recording of the note. The upload, the transcription and the rest of the pipeline were real.
- **The call report path was replayed, not received.** A Sarvam webhook payload was posted at the page to exercise the "call completed" state.

![The page on a desktop, before anything is said](docs/page-idle.png)

![A real note after it went through Saaras, Prism and the 105B: the verdict, the transcript, the ask, and every point](docs/page-result.png)

![The same result on a phone](docs/page-phone.png)

The page moves rather than swapping: the control answers a press, the question dims while the microphone is open, a hairline crosses the page while the note is being read, and the answer arrives a line at a time.

Behind it sits a field of extruded columns in real perspective, drawn with WebGL: flat and still when nothing is happening, rising with the microphone while the note is spoken, tilting with the pointer, and settling once when the answer lands. It is one ink at a few percent contrast, matte, with no glow and no bloom, and it draws nothing but a still frame when the browser asks for reduced motion or has no WebGL.

A twenty second recording of a real press and a real result is in [docs/motion.mp4](docs/motion.mp4).

## The Sarvam products in this pipeline

| Product | What it actually does here | Proven |
| --- | --- | --- |
| Saaras (speech to text) | turns the voice note into text and names the language it heard | live, all eleven languages |
| Sarvam 105B (`sarvam-105b-conversations`) | reads every point in the note, and writes the first line the agent says on the call | live, Hinglish and English notes |
| Bulbul (text to speech) | speaks the reminder in the language the person asked for | live, all eleven languages |
| Mayura (Translate) | translates the reminder when the asked-for language is not the note's | live, Hindi to Tamil, English to Odia |
| Transliterate | moves a typed Roman note into its own script before anything reads it | live, Roman Hindi and Roman Tamil |
| Document AI (Sarvam Vision) | reads a photo or PDF of a handwritten list into one chore per line | live, three chores from one photo |
| Prism | decides whether the note needs a call, and which key reaches a human on an IVR menu | live, six notes, both verdicts |
| Voice Agents | makes the call: the IVR, the human, the reference number | wired and committed, not dialled: no phone number. The button shows the script it would speak, as a dry run |
| Voice cloning | an optional reminder voice made from a short clip | live, created, spoken with, deleted |

## How to run it

Python 3.9 or newer. No dependencies outside the standard library.

```bash
git clone https://github.com/aaradhychinche-alt/kal.git
cd kal
python3 -m unittest discover
```

That prints `Ran 247 tests` and `OK`. The speech, voice and dialogue tests use a stand-in transport, so they check the request Kal builds and the errors it raises without spending a credit or uploading audio.

Text parsing needs no key:

```bash
python3 -m kal "cancel my broadband, the router keeps dying, I am not paying for January" --decide
```

```
Prism: Call for this note: 90% | Wants: cancel (93% sure) | Verdict: call
Action: cancel | About: broadband | Because: router dying | Months: january
Ready to call: yes
```

Anything that reaches Sarvam needs one key:

```bash
export SARVAM_API_KEY=your-key-here
python3 -m kal --audio note.m4a        # hear a voice note
python3 -m kal --photo chores.jpg      # read a handwritten list
python3 -m kal.web                     # the page, on http://127.0.0.1:8000
```

The call itself needs the seven Voice Agents settings, all listed in [The call itself](#the-call-itself). Six of them exist in the workspace today; the telephony pair does not.

## Architecture

```
 voice note ──► Saaras ──► Prism ──► 105B points ──► goal parser ──► Voice Agents agent ──► the call
 photo ───────► Sarvam Vision ──► one goal per chore         │                │
                                                             ▼                ▼
                                                    Bulbul reminder    webhook: what was
                                                    (any language)     agreed, reference
```

- `kal/` holds the pipeline, one module per step, standard library only.
- `agent.md` is the instruction the committed voice agent carries.
- `tests/` covers every step, including the error paths, with no network.
- `docs/` holds the screenshots above.

The demo video is in the repo: [kal-demo.mp4](kal-demo.mp4).

## What is next

- A phone line, either brought from a provider or rented from Sarvam with KYC, so the dial is one env file away from real.
- One real call to a real call centre, with the webhook landing in `apply_report()` and the reference number coming back.
- One recorded IVR, so the menus stop being transcriptions.
- A hosted link with the recording button on a real phone microphone.

# Detail

The sections below are how each step works and what was measured, in the order the pipeline runs.

## Is it worth a call?

The moment Kal dials, money starts moving: speech in, speech out, a model turn for
every exchange, and the call itself. Before that spend there is one question worth
asking, and it is a decision rather than a sentence: is this note a request that
needs a phone call at all, and if so, what does the caller want done?

Sarvam Prism answers it. Kal sends the note as the state and two typed questions,
`callable` (yes/no) and `intent` (one of the six actions, or nothing), and gets back
a probability for every option instead of a sentence to parse. It costs four rupees
per million input tokens and nothing for output: a note is about 200 tokens, so one
decision is under a tenth of a paisa and a thousand notes cost about 80 paise.

The rules in `goal.py` stay, and stay first: they are free and they are right on the
phrasings they list. Prism backs them where they are weak and overrules them where
the note is not a call at all. It is only allowed to fill a gap, never to throw away
an action the rules did read.

```bash
python3 -m kal "cancel my broadband, the router keeps dying, I am not paying for January" --decide
```

```
Prism: Call for this note: 90% | Wants: cancel (93% sure) | Verdict: call
Action: cancel | About: broadband | Because: router dying | Months: january
Ready to call: yes
```

Real notes, real answers, on 27 December 2026:

| Note | Call? | Wants | Verdict |
| --- | --- | --- | --- |
| cancel my broadband, the router keeps dying, I am not paying for January | 95% | cancel 94% | call |
| my electricity bill has a wrong charge of 400 rupees, get it refunded | 96% | refund 48% | call |
| broadband ka connection kaata do, router kharab hai | 94% | cancel 96% | call |
| the friend's note, below, in full | 95% | cancel 86% | call |
| cancel | 28% | cancel 87% | no call |
| remind me to buy milk tomorrow morning | 4% | none 93% | no call |
| what is the weather in Pune today | 7% | none 89% | no call |
| note down: wifi password is hunter2 | 4% | none 95% | no call |

Prism is told what the note is: it goes in as "a person left this note for an
assistant that makes phone calls", because read cold a long complaint reads like a
story rather than a request, and the same note scored 72% that way against 95% with
one line of context. Its probabilities are calibrated, so Kal acts above 80%, treats
anything under 50% as not a call, and asks the person in between rather than spending
a call on a guess. On the action, what matters is that an action beats "nothing is
being asked for", not that one action wins by a mile: a wrong bill reads as refund to
some and dispute to others, and both mean billing.

## Everything the person said

Four fields are what a call needs to be shaped: an action, a subject, a reason, a
month. They are not what the person said. A note that asks to cancel a line, says
the router dies every morning, says the January bill is wrong and charged more than
the plan, and mentions living in Pune is not a cancellation call with three details
thrown away: the wrong bill and the overcharge are complaints in their own right, and
a call that argues only the cancellation argues half the case.

So the 105B reads every note twice: once for the shape of the call, and once for
every point in it. `kal/dialogue.py` asks for JSON, `subject`, `reason` and `points`,
and the points are the person's own list, one short English sentence each, in the
order they said them. The rules still name the action, Prism still gates the call,
and the model's subject and reason are used when it gives them, because the rules
read a long rambling note badly ("because: broadband working" is the opposite of what
was said).

The note this was built against, from the demo, is five things in eight sentences:

> Mera broadband kaam nahi kar raha. Router baar baar band ho jaata hai, roz subah
> reset karna padta hai. January ka bill bhi galat aaya hai, maine jo plan liya tha
> usse zyada charge kiya hai. Main Pune mein rehta hoon. Mujhe ye connection cancel
> karna hai, please mera account band kar dijiye.

What Kal keeps from it:

| | |
| --- | --- |
| action | cancel |
| about | broadband connection |
| because | My broadband is not working |
| month | january |
| points | My broadband is not working · The router keeps shutting down · I have to reset it every morning · The January bill is also wrong · The plan I took has charged more · I live in Pune · I need to cancel this connection · Please close my account |

Eight lines for five complaints, on purpose. The list does not merge: a fault, a
symptom, a wrong bill, an overcharge, a place and a request each keep their own line,
because merging is what loses things (asked to group them, the same model produced
three lines and folded Pune and the cancellation into one). Nothing is dropped, and
the points travel to the call as `goal_points`, so the agent argues all of them and
`agent.md` tells it to raise every one the human has not dealt with.

## The call itself

The call is not a hand-rolled telephony client. It is a Sarvam voice agent: an agent
committed in the Voice Agents workspace holds the instruction for the call, speaks
the note's language with Bulbul, listens with Saaras, and argues with the IVR and the
human. `kal/agents.py` hands it one well-formed call and reads back what happened.

```bash
python3 -m kal "cancel my broadband, the router keeps dying" --decide --call --to +918041234567
```

The first thing the other side hears is not a template. `kal/dialogue.py` asks the
105B for it: the goal, said the way a person would say it, in the note's language,
and that line goes into the call as `initial_bot_message`. Kal asks for
`sarvam-105b-conversations`, the variant post-trained for real-time dialogue that
runs with reasoning off, because a reasoning trace on a live call is dead air; the
thinking variant is available and is told to skip the trace for the same reason.

```bash
python3 -m kal "mera broadband band karna hai, router kharab hai, January ka paisa nahi dunga" --opening
```

```
Kal opens with, in the note's own language: मेरा ब्रॉडबैंड रद्द करना है क्योंकि मेरा राउटर खराब है, और जनवरी का बिल नहीं दूँगा।
105B: 237 in, 23 out tokens, Rs 0.00295
```

Same call, forced into a language, which is what an audio note does with the language
Saaras heard:

```
$ python3 -m kal "cancel my broadband, the router keeps dying, I am not paying for January" --language en-IN --opening
Kal opens with, in English (en-IN): I need to cancel my broadband because the router keeps dying, and I am not paying for January.
105B: 225 in, 21 out tokens, Rs 0.00277
```

About three paise a line, at Sarvam's published 105B prices (Rs 10 per million input
tokens, Rs 25 per million output). If the 105B cannot be reached the call still goes
out on the goal sentence, so a model hiccup does not take the phone call with it.

**One honest limit.** Told which language to speak, the model speaks it: `--language
en-IN` gives an English line, and an audio note gives the language Saaras heard, which
is the path the demo takes. Left to decide for itself from a typed note, it reads the
Hinglish one and answers in Devanagari Hindi, which is right, but a typed Tamil note
came back in Hindi twice out of three tries. So the language is passed in whenever it
is known, and the typed-note case is the one that needs the language named.

What goes over the wire, from `kal/agents.py`:

- `app_config` names the committed agent (`app_id`, `app_version`) and the line it
  dials from (`connection_id`, `agent_phone_number`)
- `agent_variables` carries the goal: `goal_action`, `goal_subject`, `goal_reason`,
  `goal_months`, `goal_sentence` and `goal_points`, every point the person made
- `app_overrides.initial_language_name` starts the agent in the note's language
- `user_config.user_phone_number` is the number being called

`agent.md` is the instruction for that agent: greeting, guardrails (never invent an
account number or an amount, never agree to pay, accept "call back later" once and
ask for a reference), and the two variables it sets at the end, `disposition` and
`reference_number`. `read_report()` turns Sarvam's webhook into that outcome and
reference number, and `apply_report()` puts it into the call state.

**What it still needs.** Voice Agents is its own workspace at apps.sarvam.ai with its
own API key, not the Indus key Kal uses for everything else. Before a call can be
placed, seven settings have to exist, and Kal names all seven at once rather than
failing at the first hop:

| Setting | Where the value comes from |
| --- | --- |
| `SARVAM_VOICE_API_KEY` | Settings → API Key in the Voice Agents dashboard |
| `SARVAM_VOICE_ORG_ID` | the org id in the dashboard URL |
| `SARVAM_VOICE_WORKSPACE_ID` | the workspace id in the same URL |
| `SARVAM_VOICE_APP_ID` | the agent's id, from the agent's page |
| `SARVAM_VOICE_APP_VERSION` | the committed version of that agent |
| `SARVAM_VOICE_CONNECTION_ID` | Deploy → Phone Numbers, the telephony connection |
| `SARVAM_VOICE_NUMBER` | the number the agent dials from, in E.164 |

Four of the seven exist in the workspace today: the API key, the org id, the
workspace id, and the agent's id with its committed version. The connection and the
number are the telephony: either an Exotel, Twilio, Plivo, Smartflo, Pulse, Intalk,
Vobiz or SIP account, or a number rented from Sarvam, which needs KYC. Until one of
those exists the honest answer is that Kal can plan the call and cannot place it, and
that is what the CLI says instead of pretending. A trial number from a third-party
provider has its own limits: a Twilio trial number can only dial numbers verified on
that account, which is no use for a call centre.

## The machine that answers first

A call starts with a robot. "For existing customer press 1, for new home connection
press 2" and a person gets through by knowing what they want and guessing which door
leads to it. Kal has to do that from the words alone, and it has to know when the
right move is to press nothing.

Three pieces, kept apart so each can be tested on its own:

- `parse_menu()` reads what came down the line into keys and what each one is for.
  It reads "press 1", "1 dabaiye", "कुंजी 1 दबाएं", "1. Bill payment" and a language
  menu, and it never invents a key that was not said.
- `choose()` picks the key. It is a choice among the keys the menu actually offered,
  which is what Sarvam Prism is for: the menu and the goal go in as the state, the
  offered keys as the options, and a `hold` option for "none of these". A language
  menu is answered from the note's language without asking a model at all. If Prism
  is unreachable, the words on the menu decide, and the answer says so.
- `IvrSession` is the policy across a call, and it remembers what was pressed. A hold
  recording is waited out. A machine asking for an account number Kal does not have
  gets the operator key. A menu that comes round a second time gets the operator key
  if it has one, and a stop if it does not. Four presses and it stops.

`review_call()` runs a finished call's transcript through the same component, which
is how a call that died in the IVR gets explained: which menu it stopped at, and what
that menu wanted.

```bash
python3 -m kal "cancel my broadband, the router keeps dying, I am not paying for January" --ivr menu.txt
python3 -m kal "cancel my broadband" --ivr call.json    # a webhook payload: reports how the IVR went
```

**Run against the real Prism, on transcribed menus.** These are the moves it made on
27 December 2026, through the CLI and the session, with no stand-ins:

| The machine said | Kal |
| --- | --- |
| ACT level 1: existing customer 1, new home connection 2, office or enterprise 3 | press 1, "existing customer", 96% |
| ACT level 2: broadband 1, cable or digital TV 2 | press 1, "Broadband", 96% |
| ACT level 3: Karnataka 1, Telangana 2, Tamil Nadu 3, and so on | give up: nothing on that menu fits and there is no key to a person |
| "Hindi ke liye 1 dabaiye. English ke liye 2 dabaiye." with a Hindi note | press 1, from the note's language, no model asked |
| "Please enter your 10 digit mobile number registered with us." | press 0: it wants a number Kal does not have |
| "Your call is important to us. Please stay on the line." | wait: no keys, so hold |

That third row is the honest one and the useful one. The region menu has six doors
and none of them is right for a caller whose city the note never mentioned, so Kal
stops instead of picking a state at random. A call that needs that menu needs the
region in the request first.

**What has not been tested.** Kal has never heard a live IVR. The menus above are
transcribed from a published listing of ACT Fibernet's helpline
(https://www.indiacustomercare.com/act-fibernet-customer-care-numbers, a third-party
page, not a recording) and from the shapes Indian call centre menus come in. The
decision logic is tested against those fixtures and against the real model; the
pressing is not tested at all, because a key press needs a phone line. The Voice
Agents agent presses its own keys during a real call, so this component is the
decision layer for the loop Kal drives itself, and the operator keys it would use are
passed into the live call as `ivr_operator_keys` so the two paths cannot disagree
about how to reach a person.

## The page

`python3 -m kal.web` serves one page on http://127.0.0.1:8000, sized for a phone.
The surface is one input and one answer: a wordmark, a question, a strip with one
primary control on it, and then whatever the note or the photo produced. No model
name, no score, no job log and no settings are on the first screen; the machinery
stays in the code, and a test fails if a model name ever appears on the page.
The button opens the microphone with `getUserMedia`, records with `MediaRecorder`
until it is pressed again, and posts the audio to `/api/run`, which runs exactly what
the CLI runs: Saaras hears the note, Prism decides whether it needs a call, the 105B
names the subject, the reason and every point, and the goal parser shapes the call.
There is no pre-recorded run behind the button, and nothing caps the length: chunks
arrive every half second, the buffered data is asked for before the recorder stops,
and the blob is built after the last chunk is in hand, so a twenty second note is
twenty seconds and not six. Nothing between Saaras and the line rewrites it: what
the page prints is the transcription exactly as the model returned it.

The transcript is shown once, the way the person speaks: a Hindi note comes back in
Roman letters as Hinglish, and a note in any other language keeps its own script.
That one line is what Prism, the goal parser and the points list read, so a Hindi
note costs two Saaras calls, not three, and the same words are never printed twice.
The English a reader needs is in the points list, which is plain English whatever
language the note came in.
The sample is a second button that says it is a sample, and its result is labelled
"sample note" so nobody mistakes one for the other.

A third button sends a photo or a PDF of a handwritten list to `/api/photo`, which
runs it through Sarvam Vision and prints one line per chore: the action, what it is
about, the date if one was written next to it and the reason. The photo is read on
its own and does not touch the note, the session or the call: the status line says
"Read the photo" and the note path is left exactly as it was.

The page says what happened in one line above the answer, because that is the
question a stranger has:

Under it, "the ask" keeps the four fields the call is shaped by and the list keeps
every point Kal heard, so nothing a person said disappears between the microphone and
the phone.

| The line | What it means |
| --- | --- |
| Recording 0:07 | the microphone is open and the timer is running |
| Reading the note | the audio is with Sarvam |
| Ready to call | the goal is complete and Prism says it is a call |
| Needs one more detail | something is missing, or Prism is not sure enough to spend a call |
| Not a call | Prism read it as a note, a question or a reminder |
| Calling | a call was placed and is running |
| Call completed | the call came back, with what was agreed and the reference number |
| Could not call | the call was refused, with the reason |

Placing the call asks for the company's number first, then says exactly what is
missing if the telephony is not set up: the same seven settings the CLI lists, on
the page, rather than a button that does nothing. When a call ends, Sarvam posts its
webhook to `/api/webhook`, the page picks up the outcome on its next poll, and the
status line becomes "Call completed" with the reference number.

**Cost guard.** Every note spends Sarvam credits: two speech calls for a Hindi note
and one for any other language, plus a Prism decision. A photo is one Vision job. So the page refuses audio over 2 MB before sending it, accepts three notes
per ten minutes per address, and serves the sample from a file in the repo instead of
making a fresh text-to-speech call each time.

**Tested where, and what was not.** The recording path was run in a real Chrome with
`MediaRecorder` and a real upload, and the audio it recorded went through the real
Saaras, Prism and 105B calls. A twenty second note recorded from press to press: the
page reported `Recording 0:21`, the whole note came back, the transcript line was one
line of Hinglish, the card listed all eight points, and the line said "Ready to call"
at 95%. The microphone in that test was Chrome's synthetic
audio device fed with a recording of the note, not a physical microphone in someone's
hand, so the one thing still unproven is a real person speaking into a real phone. The
"Call completed" state was exercised by replaying a Sarvam webhook payload at the
page, not by a real call, because a real call needs the phone number the README lists
above.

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
| `SARVAM_API_KEY` | `--audio`, `--decide`, and every later Sarvam call except the phone call itself | Create one at https://indus.sarvam.ai |
| `SARVAM_VOICE_*` | `--call` only | Seven settings, all listed under [The call itself](#the-call-itself); Voice Agents has its own key, not the Indus one |

Text-only parsing works without a key. `--decide` and `--call` say what is missing
and where to get it.

## Layout

```
kal/
  __main__.py   python -m kal
  agents.py     the call itself, through Voice Agents
  cli.py        argument parsing and output
  clone.py      optional cloned voice for the reminder
  dialogue.py   the 105B: what Kal says first, and what to say next
  ivr.py        the menu the machine says, and which key to press
  decide.py     Prism: is this note a call at all, and what does it want?
  config.py     environment settings, both Sarvam keys
  goal.py       spoken request -> call goal
  languages.py  which languages work end to end, and which are heard only
  reminder.py   the line Kal says back, translated if asked
  translate.py  one line, another language
  transliterate.py  typed Roman note -> its own script
  vision.py     a photo of a list -> one goal per chore
  sample-note.wav  the note the page's sample button sends
  speech.py     audio -> text through Saaras
  state.py      one call: stages, turns, outcome, reference
agent.md        the voice agent's instruction, committed in the dashboard
tests/
  test_agents.py
  test_web.py
  test_ivr.py
  test_clone.py
  test_decide.py
  test_goal.py
  test_languages.py
  test_speech.py
  test_state.py
  test_translate.py
  test_transliterate.py
  test_vision.py
  test_voice.py
```

## License

MIT. See LICENSE.
