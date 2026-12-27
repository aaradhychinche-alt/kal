"""A page that records a real voice note and shows what Kal understood.

    export SARVAM_API_KEY=...
    python3 -m kal.web
    open http://127.0.0.1:8000

The microphone is real. The button opens it with getUserMedia, records with
MediaRecorder, and posts the audio to /api/run, which is the same pipeline the CLI
runs: Saaras hears the note twice (once in its own words, once in English), Prism
decides whether it needs a call at all, and the goal parser turns it into an
action, a subject and a reason. Nothing on this page is a recording of a previous
run; the sample is offered as a separate button and says so on the tin.

The page has one status line, because the question a stranger has is "what
happened?". It moves through recording, reading, and then one of:

    Ready to call      the goal is complete and Prism says it is a call
    Needs one more detail   something is missing, or Prism is not sure
    Not a call         Prism read it as a note, a question or a reminder
    Calling            a call was placed and is running
    Call completed     the call came back, with what was agreed and the reference
    Could not call     the call was refused, with the reason

Cost guard: the page spends Sarvam credits on every note (two speech calls and a
Prism decision), so it is capped. Audio over 2 MB is refused before anything is
sent, only three notes are accepted per ten minutes per address, and the sample is
a file on disk rather than a fresh text-to-speech call each time.
"""

import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import languages
from .agents import CallError, apply_report, e164, place_call, read_report
from .config import ConfigError, missing_voice_settings, sarvam_api_key
from .decide import DecisionError, decide, sharpen
from .dialogue import DialogueError, Reading, read_reading
from .goal import Goal, is_actionable, parse_goal
from .speech import SpeechError, transcribe
from .state import CallState
from .vision import VisionError, read_tasks

HOST = os.environ.get("KAL_HOST", "127.0.0.1")
PORT = int(os.environ.get("KAL_PORT", "8000"))

# What the microphone may send, and how often. A twenty second note is about a
# hundred kilobytes of Opus, so 2 MB is generous and still a hard stop.
MAX_AUDIO_BYTES = 2 * 1024 * 1024
# A phone photo of a page is a few megabytes, and Sarvam Vision also takes a PDF.
MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_RUNS_PER_WINDOW = 3
WINDOW_SECONDS = 600

AUDIO_TYPES = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
}

PHOTO_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "application/pdf": "pdf",
}

SAMPLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample-note.wav")

# The one line a stranger reads to know what happened.
STATE_LABELS = {
    "ready": "Ready to call",
    "needs-detail": "Needs one more detail",
    "not-a-call": "Not a call",
    "calling": "Calling",
    "completed": "Call completed",
    "failed": "Could not call",
}


class Guard:
    """The cost guard: how much audio, and how many notes per address."""

    def __init__(self, max_runs=MAX_RUNS_PER_WINDOW, window=WINDOW_SECONDS):
        self.max_runs = max_runs
        self.window = window
        self.runs = {}
        self.lock = threading.Lock()

    def allow(self, client, now=None):
        now = time.time() if now is None else now
        with self.lock:
            recent = [stamp for stamp in self.runs.get(client, []) if now - stamp < self.window]
            if len(recent) >= self.max_runs:
                self.runs[client] = recent
                return False
            recent.append(now)
            self.runs[client] = recent
            return True

    def retry_after(self, client, now=None):
        now = time.time() if now is None else now
        with self.lock:
            recent = self.runs.get(client, [])
            if not recent:
                return 0
            return max(0, int(self.window - (now - min(recent))))


GUARD = Guard()
SESSIONS = {}
SESSIONS_LOCK = threading.Lock()


def state_for(goal, decision=None):
    """The word the page shows, from what Kal knows about this note."""
    if decision is not None and decision.verdict == "no call":
        # Prism read it as something other than a call request. If the rules still
        # found an action in it ("cancel", and nothing else), what is missing is the
        # detail, not the intent, so say that instead.
        return "needs-detail" if goal.action else "not-a-call"
    if decision is not None and decision.verdict == "ask":
        return "needs-detail"
    if not is_actionable(goal):
        return "needs-detail"
    return "ready"


def read_note(audio_path, transcribe_fn=None, decide_fn=None, reading_fn=None):
    """The whole pipeline for one note: hear it, decide about it, understand it.

    The note is shown once, the way the person said it: a Hindi note comes back in
    Roman letters as Hinglish, and a note in any other language keeps its own script.
    That one line is what Prism, the goal parser and the points list read, so a note
    costs two Saaras calls at most and the page never shows the same note twice.
    """
    hear = transcribe_fn or transcribe
    judge = decide_fn or decide
    read = reading_fn or read_reading

    spoken = hear(audio_path, mode="transcribe")

    primary = spoken.text or ""
    primary_label = languages.describe(spoken.language)
    if languages.normalise(spoken.language) == "hi-IN":
        roman = hear(audio_path, mode="translit")
        if (roman.text or "").strip():
            primary = roman.text
            primary_label = "Hinglish"

    decision = None
    decision_error = ""
    try:
        decision = judge(primary)
    except (ConfigError, DecisionError) as error:
        decision_error = str(error)

    goal = parse_goal(primary)
    if decision is not None:
        goal = sharpen(goal, decision)

    # Everything the person said, not only the four fields the call is shaped by. The
    # model names the subject and the reason too, because the rules read a long,
    # rambling note badly: "because: broadband working" is the opposite of what was said.
    points_error = ""
    try:
        reading = read(primary)
    except (ConfigError, DialogueError) as error:
        reading = Reading()
        points_error = str(error)
    goal.points = reading.points
    if reading.subject:
        goal.subject = reading.subject
    if reading.reason:
        goal.reason = reading.reason

    speaking, fell_back = languages.answer_language(spoken.language)
    answer = {
        "state": state_for(goal, decision),
        "heard": {
            "text": spoken.text,
            "language": spoken.language,
            "language_name": languages.describe(spoken.language),
            "probability": spoken.language_probability,
        },
        "transcript": {
            "primary": primary,
            "primary_label": primary_label,
        },
        "language": {
            "answer": speaking.code,
            "answer_name": speaking.name,
            "partial": fell_back,
        },
        "goal": {
            "action": goal.action,
            "subject": goal.subject,
            "reason": goal.reason,
            "months": goal.months,
            "points": goal.points,
            "sentence": goal.sentence(),
            "brief": goal.brief(),
            "ready": is_actionable(goal),
        },
        "points_error": points_error,
    }
    if decision is not None:
        answer["prism"] = {
            "verdict": decision.verdict,
            "callable": round(decision.callable_probability, 3),
            "action": decision.action,
            "action_probability": round(decision.action_probability, 3),
        }
    elif decision_error:
        answer["prism"] = {"verdict": "", "error": decision_error}
    return answer


def read_photo(path):
    """Read a photographed list into tasks with Sarvam Vision."""
    return read_tasks(path)


def start_call(session_id, to_number=""):
    """Place the call for a ready note, or say exactly what is missing."""
    with SESSIONS_LOCK:
        session = SESSIONS.get(session_id)
        if session is None:
            return 404, {"error": "that note is not on this page any more"}
        goal = session["goal"]
        state = session["call"]

    if not (to_number or "").strip():
        return 200, {"state": "ready", "blocked": "Tell Kal which number to ring: the company's number, in E.164."}
    try:
        to_number = e164(to_number)
    except CallError as error:
        return 200, {"state": "ready", "blocked": str(error)}

    missing = missing_voice_settings()
    if missing:
        return 200, {
            "state": "ready",
            "blocked": "The call needs a phone number behind it: " + ", ".join(
                variable for variable, _ in missing
            ),
            "missing": [{"variable": variable, "where": where} for variable, where in missing],
        }

    try:
        attempt = place_call(
            goal,
            to_number,
            webhook_url=session.get("webhook") or None,
            metadata={"session": session_id},
        )
    except (ConfigError, CallError) as error:
        return 200, {"state": "failed", "error": str(error)}

    with SESSIONS_LOCK:
        state.update({"state": "calling", "attempt_id": attempt.attempt_id})
    return 200, {"state": "calling", "attempt_id": attempt.attempt_id}


def finish_call(payload):
    """A call came back: put it in the session and say what happened."""
    report = read_report(payload)
    metadata = ((payload or {}).get("webhook_config") or {}).get("metadata") or {}
    session_id = str(metadata.get("session") or "")
    with SESSIONS_LOCK:
        session = SESSIONS.get(session_id)
        if session is not None:
            session["call"].update({
                "state": "completed" if report.connected else "failed",
                "outcome": report.outcome,
                "reference": report.reference,
                "status": report.status,
                "duration": report.duration,
                "turns": len(report.transcript),
            })
            call_state = session.get("call_state")
            if call_state is not None:
                try:
                    apply_report(call_state, report)
                except ValueError:
                    pass
    return report


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0a0b0c">
<title>Kal</title>
<style>
  :root {
    --bg: #0a0b0c; --ink: #f2f4f7; --body: #cfd5dc; --muted: #79818b;
    --faint: #565e68; --line: #171a1e; --line-strong: #2b3138;
    --t-2: 10px; --t-1: 11px; --t0: 13px; --t1: 15px; --t2: 17px; --t3: 19px;
    --t4: clamp(28px, 5.4vw, 42px);
  }
  * { box-sizing: border-box; }
  body { margin: 0; min-height: 100%; background: #0a0b0c; color: #eceff3;
         font: 16px/1.55 ui-sans-serif, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         -webkit-font-smoothing: antialiased; }
  .top { position: absolute; inset: 0 0 auto 0; padding: 26px 28px; display: flex;
         align-items: center; justify-content: space-between; pointer-events: none; }
  .mark { font-size: 11px; letter-spacing: .34em; text-transform: uppercase; color: #7d858f; }
  main { min-height: 100vh; min-height: 100dvh; display: flex; flex-direction: column;
         justify-content: flex-start; width: 100%; max-width: 640px; margin: 0 auto;
         padding: 132px 28px 152px; }
  body:not(.answered) main { justify-content: center; padding-top: 104px; }
  h1 { margin: 0; font-size: var(--t4); font-weight: 400; letter-spacing: -.02em;
       line-height: 1.14; color: #f3f5f8; }
  .sub { margin: 14px 0 0; color: var(--muted); font-size: var(--t1); }
  body.answered #lede, body.answered #sub { display: none; }
  #status { display: none; border-top: 1px solid #171a1e; padding-top: 16px; font-size: 11px;
            letter-spacing: .2em; text-transform: uppercase; color: #8b939e; }
  #status.on { display: block; }
  #why { display: block; margin-top: 8px; font-size: 14px; letter-spacing: 0;
         text-transform: none; color: #6b7280; }
  #why:empty { display: none; }
  .line { margin-top: 28px; }
  .line .who { font-size: 11px; letter-spacing: .2em; text-transform: uppercase; color: #565e68; }
  .line .said { margin-top: 8px; font-size: var(--t2); line-height: 1.55; color: #a9b1ba; }
  .card { margin-top: 32px; border-top: 1px solid #171a1e; padding-top: 18px; }
  .card.hidden { display: none; }
  .label { font-size: 11px; letter-spacing: .2em; text-transform: uppercase; color: #565e68; }
  .rows { margin-top: 12px; }
  .row { display: grid; grid-template-columns: 84px 1fr; gap: 16px; padding: 7px 0; font-size: 15px; }
  .row span:first-child { color: #6b7280; }
  .row span:last-child { color: #cfd5dc; }
  .points { list-style: none; margin: 14px 0 0; padding: 0; }
  .points li { padding: 13px 0; border-top: 1px solid #131619; font-size: var(--t2); color: var(--body); }
  .hint { color: #6b7280; font-size: 13px; margin-top: 5px; }
  .err { margin-top: 22px; color: #c8746a; font-size: 14px; white-space: pre-wrap; }
  .call { margin-top: 34px; border-top: 1px solid #171a1e; padding-top: 18px; }
  .call input { width: 100%; margin-top: 12px; padding: 12px 0; background: transparent;
                border: 0; border-bottom: 1px solid #262b31; color: var(--ink);
                font: 16px/1.2 inherit; border-radius: 0; -webkit-appearance: none; appearance: none;
                transition: border-color .12s ease; }
  .call input::placeholder { color: #4b535c; letter-spacing: 0; }
  .call input:hover { border-bottom-color: #333a42; }
  .call input:focus { outline: none; border-bottom-color: #6f7b88; }
  .call button { margin-top: 18px; }
  .strip { position: fixed; inset: auto 0 0 0; display: flex; gap: 8px; align-items: center;
           padding: 14px 0 calc(14px + env(safe-area-inset-bottom));
           justify-content: center;
           background: rgba(10, 11, 12, .9);
           -webkit-backdrop-filter: blur(20px) saturate(120%);
           backdrop-filter: blur(20px) saturate(120%); border-top: 1px solid #171a1e; }
  button { font: inherit; color: var(--body); background: transparent; border: 1px solid var(--line-strong);
           border-radius: 2px; padding: 0 20px; height: 50px; cursor: pointer;
           font-size: var(--t-1); letter-spacing: .18em; text-transform: uppercase;
           transition: background-color .12s ease, border-color .12s ease, color .12s ease;
           -webkit-appearance: none; appearance: none; }
  button:hover { border-color: #3b434c; color: var(--ink); }
  button:active { background: #101317; border-color: #3b434c; }
  button:focus-visible { outline: 1px solid #6f7b88; outline-offset: 3px; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  .strip-inner { display: flex; gap: 10px; align-items: center; width: 100%; max-width: 640px;
                 padding: 0 28px; }
  .alts { display: flex; gap: 2px; align-items: center; }
  #record { background: #ece8e0; border-color: #cfc9bd; color: #0b0c0d; flex: 1; max-width: 260px;
            height: 52px; letter-spacing: .24em; font-weight: 500; }
  #record:hover { background: #f7f4ee; border-color: #e2ddd3; color: #0b0c0d; }
  #record:active { background: #e2ddd3; border-color: #c9c3b6; color: #0b0c0d; }
  #record:focus-visible { outline: 1px solid #f2f4f7; outline-offset: 3px; }
  #record.live { background: #f0c9c3; border-color: #b98c85; color: #241010; }
  #record.loading { background: #c9c4ba; border-color: #b6b0a5; color: #4a4740; }
  .strip .ghost { border-color: transparent; padding: 0 12px; color: var(--muted); }
  .strip .ghost:hover { color: var(--ink); border-color: transparent; background: transparent; }
  .strip .ghost:active { background: transparent; }
  @media (max-width: 520px) {
    main { padding: 88px 20px 156px; }
    .top { padding: 20px 20px; }
    button { height: 48px; padding: 0 16px; }
    .strip { padding: 12px 0 calc(12px + env(safe-area-inset-bottom)); }
    .strip-inner { padding: 0 20px; }
    .strip-inner { flex-direction: column; align-items: stretch; gap: 8px; }
    .alts { justify-content: center; order: 1; }
    #record { order: 2; max-width: none; }
    .alts .ghost { height: 36px; }
    .row { grid-template-columns: 74px 1fr; gap: 12px; }
    .line .said { font-size: 17px; }
  }
</style>
</head>
<body>
<header class="top"><span class="mark">Kal</span></header>
<main>
  <h1 id="lede">What are you putting off?</h1>
  <p class="sub" id="sub">Say it. Or send a photo of the list.</p>
  <div id="status" data-state="idle"><span id="statusText"></span><span id="why"></span></div>
  <div id="lines"></div>
  <div class="card hidden" id="card"></div>
  <div id="photoWrap"></div>
  <div id="callWrap"></div>
  <div class="err" id="err"></div>
</main>
<footer class="strip">
  <div class="strip-inner">
    <button id="record" aria-label="Record your note">Speak</button>
    <div class="alts">
      <button id="sample" class="ghost" aria-label="Or try a sample note">Sample</button>
      <button id="photo" class="ghost" aria-label="Or send a photo of a handwritten list">Photo</button>
    </div>
  </div>
  <input type="file" id="photoFile" accept="image/*,application/pdf" hidden>
</footer>
<script>
const recordBtn = document.getElementById('record');
const sampleBtn = document.getElementById('sample');
const photoBtn = document.getElementById('photo');
const photoFile = document.getElementById('photoFile');
const photoWrap = document.getElementById('photoWrap');
const statusEl = document.getElementById('status');
const statusText = document.getElementById('statusText');
const whyEl = document.getElementById('why');
const linesEl = document.getElementById('lines');
const cardEl = document.getElementById('card');
const callWrap = document.getElementById('callWrap');
const errEl = document.getElementById('err');

let recorder = null;
let chunks = [];
let timer = null;
let sessionId = null;

function setStatus(state, text, why) {
  statusEl.dataset.state = state;
  statusText.textContent = text || '';
  whyEl.textContent = why || '';
  statusEl.classList.toggle('on', !!text);
}

function answered(on) {
  document.body.classList.toggle('answered', !!on);
}

function busy(on) {
  recordBtn.disabled = !!on;
  sampleBtn.disabled = !!on;
  photoBtn.disabled = !!on;
  recordBtn.textContent = on ? 'Reading' : 'Speak';
  recordBtn.classList.toggle('loading', !!on);
}

function clearOutput() {
  linesEl.innerHTML = '';
  cardEl.className = 'card hidden';
  cardEl.innerHTML = '';
  callWrap.innerHTML = '';
  photoWrap.innerHTML = '';
  errEl.textContent = '';
  setStatus('idle', '', '');
  answered(false);
}

function addLine(transcript) {
  const el = document.createElement('div');
  el.className = 'line';
  const who = document.createElement('div');
  who.className = 'who';
  who.textContent = 'you said';
  const said = document.createElement('div');
  said.className = 'said';
  said.textContent = transcript.primary || '';
  el.appendChild(who);
  el.appendChild(said);
  linesEl.appendChild(el);
}

function goalCard(goal, isSample) {
  const rows = [
    ['action', goal.action || 'unclear'],
    ['about', goal.subject || 'unclear'],
    ['because', goal.reason || 'not said'],
    ['month', (goal.months || []).join(', ') || 'none'],
  ];
  const points = goal.points || [];
  cardEl.className = 'card';
  cardEl.innerHTML = '<div class="label">the ask' + (isSample ? ' (sample note)' : '') +
    '</div><div class="rows">' +
    rows.map(function () { return '<div class="row"><span></span><span></span></div>'; }).join('') + '</div>';
  const cells = cardEl.querySelectorAll('.row');
  rows.forEach(function (pair, i) {
    cells[i].firstChild.textContent = pair[0];
    cells[i].lastChild.textContent = pair[1];
  });
  if (points.length) {
    const head = document.createElement('div');
    head.className = 'label';
    head.style.marginTop = '26px';
    head.textContent = 'everything you said (' + points.length + ')';
    cardEl.appendChild(head);
    const list = document.createElement('ul');
    list.className = 'points';
    points.forEach(function (point) {
      const item = document.createElement('li');
      item.textContent = point;
      list.appendChild(item);
    });
    cardEl.appendChild(list);
  }
}

function showCallButton() {
  callWrap.innerHTML = '';
  const wrap = document.createElement('div');
  wrap.className = 'call';
  const label = document.createElement('div');
  label.className = 'label';
  label.textContent = 'the number to ring';
  const input = document.createElement('input');
  input.type = 'tel';
  input.id = 'to';
  input.placeholder = '+91 80412 34567';
  const button = document.createElement('button');
  button.textContent = 'Place the call';
  button.addEventListener('click', function () { placeCall(button, input.value); });
  wrap.appendChild(label);
  wrap.appendChild(input);
  wrap.appendChild(button);
  callWrap.appendChild(wrap);
}

async function placeCall(button, to) {
  if (!sessionId) return;
  button.disabled = true;
  setStatus('calling', 'Calling', 'the call is running; the outcome arrives when it ends');
  let data;
  try {
    const res = await fetch('/api/call', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session: sessionId, to: to || '' })
    });
    data = await res.json();
  } catch (e) {
    setStatus('failed', 'Could not call', String(e));
    button.disabled = false;
    return;
  }
  if (data.state === 'calling') {
    pollCall();
    return;
  }
  if (data.blocked) {
    setStatus('ready', 'Needs a call', data.blocked);
    button.disabled = false;
    return;
  }
  setStatus('failed', 'Could not call', data.error || 'the call was refused');
  button.disabled = false;
}

let watcher = null;

function watchSession() {
  if (watcher) clearInterval(watcher);
  if (!sessionId) return;
  watcher = setInterval(async function () {
    try {
      const res = await fetch('/api/state?session=' + encodeURIComponent(sessionId));
      if (!res.ok) return;
      const data = await res.json();
      if (data.state === 'completed' || data.state === 'failed') {
        clearInterval(watcher);
        watcher = null;
        callWrap.innerHTML = '';
        setStatus(data.state, data.state === 'completed' ? 'Call completed' : 'Could not call',
          data.reference ? 'reference ' + data.reference : (data.outcome || ''));
      }
    } catch (e) { /* keep watching */ }
  }, 4000);
}

async function pollCall() {
  if (!sessionId) return;
  try {
    const res = await fetch('/api/state?session=' + encodeURIComponent(sessionId));
    const data = await res.json();
    if (data.state === 'completed' || data.state === 'failed') {
      setStatus(data.state, data.state === 'completed' ? 'Call completed' : 'Could not call',
        data.reference ? 'reference ' + data.reference : (data.outcome || ''));
      return;
    }
  } catch (e) { /* keep waiting */ }
  setTimeout(pollCall, 3000);
}

async function send(blob, isSample) {
  clearOutput();
  answered(true);
  setStatus('reading', 'Reading', isSample ? 'a sample note, through the same pipeline' : 'hearing it, deciding whether it needs a call');
  busy(true);
  let data;
  try {
    const res = await fetch('/api/run', {
      method: 'POST',
      headers: { 'Content-Type': blob.type || 'audio/webm' },
      body: blob
    });
    data = await res.json();
  } catch (e) {
    setStatus('failed', 'Nothing came back', String(e));
    busy(false);
    return;
  }
  busy(false);
  if (data.error) {
    setStatus('failed', 'Nothing came back', data.error);
    return;
  }
  sessionId = data.session;
  if (data.transcript) addLine(data.transcript);
  goalCard(data.goal, isSample);
  watchSession();
  if (data.state === 'ready') {
    setStatus('ready', 'Needs a call', 'Kal knows what to ask for');
    showCallButton();
  } else if (data.state === 'needs-detail') {
    setStatus('needs-detail', 'One detail missing', 'say what to do, and what it is about');
  } else {
    setStatus('not-a-call', 'Not a call', 'this reads as a note or a reminder');
  }
}

async function toggleRecording() {
  if (recorder && recorder.state === 'recording') {
    try { recorder.requestData(); } catch (e) { /* nothing buffered */ }
    recorder.stop();
    return;
  }
  errEl.textContent = '';
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    setStatus('failed', 'No microphone', 'the browser did not give the microphone: ' + e.name);
    return;
  }
  chunks = [];
  recorder = new MediaRecorder(stream, { audioBitsPerSecond: 32000 });
  recorder.addEventListener('dataavailable', function (event) {
    if (event.data && event.data.size) chunks.push(event.data);
  });
  recorder.addEventListener('error', function (event) {
    setStatus('failed', 'Recording failed', String(event.error || event));
  });
  recorder.addEventListener('stop', function () {
    clearInterval(timer);
    stream.getTracks().forEach(function (track) { track.stop(); });
    recordBtn.textContent = 'Speak';
    recordBtn.classList.remove('live');
    const seconds = Math.floor((Date.now() - started) / 1000);
    // The final chunk is delivered just before stop; wait for it to be in hand
    // before the blob is built, or the end of the note is lost.
    setTimeout(function () {
      const blob = new Blob(chunks, { type: (recorder && recorder.mimeType) || 'audio/webm' });
      if (blob.size < 1000) {
        setStatus('failed', 'Nothing recorded', 'the recording was empty; try again');
        return;
      }
      send(blob, false);
    }, 120);
  });
  // A chunk every half second, so a long note never depends on one buffer at the end.
  recorder.start(500);
  recordBtn.textContent = 'Stop';
  recordBtn.classList.add('live');
  const started = Date.now();
  answered(true);
  setStatus('recording', 'Recording', 'tap stop when you are done');
  timer = setInterval(function () {
    const seconds = Math.floor((Date.now() - started) / 1000);
    statusText.textContent = 'Recording ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  }, 250);
}

recordBtn.addEventListener('click', toggleRecording);

sampleBtn.addEventListener('click', async function () {
  setStatus('reading', 'Loading the sample', '');
  answered(true);
  try {
    const res = await fetch('/sample.wav');
    if (!res.ok) throw new Error('no sample file');
    const blob = await res.blob();
    send(new Blob([blob], { type: 'audio/wav' }), true);
  } catch (e) {
    setStatus('failed', 'No sample', String(e));
  }
});

photoBtn.addEventListener('click', function () { photoFile.click(); });

photoFile.addEventListener('change', function () {
  const file = photoFile.files && photoFile.files[0];
  photoFile.value = '';
  if (file) sendPhoto(file);
});

async function sendPhoto(file) {
  clearOutput();
  answered(true);
  busy(true);
  setStatus('reading', 'Reading the photo', '');
  let data;
  try {
    const res = await fetch('/api/photo', {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file
    });
    data = await res.json();
  } catch (e) {
    setStatus('failed', 'The photo did not go through', String(e));
    busy(false);
    return;
  }
  busy(false);
  if (data.error) {
    setStatus('failed', 'Could not read that', data.error);
    return;
  }
  const card = document.createElement('div');
  card.className = 'card';
  const head = document.createElement('div');
  head.className = 'label';
  head.textContent = 'from the photo (' + data.tasks.length + ')';
  card.appendChild(head);
  const list = document.createElement('ul');
  list.className = 'points';
  data.tasks.forEach(function (task) {
    const item = document.createElement('li');
    item.textContent = [task.action, task.subject].filter(Boolean).join(' ') || 'unclear';
    const extra = [task.when, task.reason].filter(Boolean).join(' · ');
    if (extra) {
      const sub = document.createElement('div');
      sub.className = 'hint';
      sub.textContent = extra;
      item.appendChild(sub);
    }
    list.appendChild(item);
  });
  card.appendChild(list);
  photoWrap.appendChild(card);
  setStatus('idle', 'Read from a photo', 'a photo is not a call; speak when you want one made');
}
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "Kal"

    def _send(self, status, body, content_type, close=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload), "application/json")

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
            return
        if parsed.path == "/sample.wav":
            if not os.path.exists(SAMPLE_PATH):
                self._send(404, "no sample", "text/plain; charset=utf-8")
                return
            with open(SAMPLE_PATH, "rb") as handle:
                self._send(200, handle.read(), "audio/wav")
            return
        if parsed.path == "/api/state":
            session_id = (parse_qs(parsed.query).get("session") or [""])[0]
            with SESSIONS_LOCK:
                session = SESSIONS.get(session_id)
                if session is None:
                    self._json(404, {"error": "no such note"})
                    return
                self._json(200, dict(session["call"], state=session["call"].get("state", session["state"])))
            return
        self._send(404, "not here", "text/plain; charset=utf-8")

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/webhook":
            try:
                payload = json.loads(self._body().decode("utf-8") or "{}")
            except ValueError:
                self._json(400, {"error": "not json"})
                return
            report = finish_call(payload)
            self._json(200, {"received": True, "status": report.status})
            return

        if parsed.path == "/api/call":
            try:
                body = json.loads(self._body().decode("utf-8") or "{}")
            except ValueError:
                self._json(400, {"error": "not json"})
                return
            status, answer = start_call(
                str(body.get("session") or ""), str(body.get("to") or "")
            )
            self._json(status, answer)
            return

        if parsed.path == "/api/photo":
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_PHOTO_BYTES:
                self.rfile.read(min(length, MAX_PHOTO_BYTES + 1))
                self._json(
                    413,
                    {"error": "that photo is %.1f MB; the page accepts up to 8 MB" % (length / 1048576.0)},
                )
                return
            photo = self._body()
            content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            suffix = PHOTO_TYPES.get(content_type)
            if suffix is None:
                self._json(
                    415,
                    {"error": "send the photo as jpeg, png, webp or pdf, not " + (content_type or "nothing")},
                )
                return
            if len(photo) < 1000:
                self._json(400, {"error": "that file was empty"})
                return
            client = self.client_address[0]
            if not GUARD.allow(client):
                wait = GUARD.retry_after(client)
                self._json(
                    429,
                    {"error": "three reads every ten minutes is the limit here; try again in %d seconds" % wait},
                )
                return
            path = os.path.join("/tmp", "kal-page-%s.%s" % (uuid.uuid4().hex, suffix))
            try:
                with open(path, "wb") as handle:
                    handle.write(photo)
                reading = read_photo(path)
            except ConfigError as error:
                self._json(200, {"error": str(error)})
                return
            except VisionError as error:
                self._json(200, {"error": "Sarvam could not read that page: " + str(error)})
                return
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            self._json(
                200,
                {
                    "tasks": [
                        {"action": t.action, "subject": t.subject, "reason": t.reason, "when": t.when}
                        for t in reading.tasks
                    ],
                    "pages": reading.pages,
                    "job": reading.job_id,
                },
            )
            return

        if parsed.path != "/api/run":
            self._send(404, "not here", "text/plain; charset=utf-8")
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_AUDIO_BYTES:
            # Read what the client is sending before answering, or it sees a closed
            # connection instead of the reason.
            self.rfile.read(min(length, MAX_AUDIO_BYTES + 1))
            self._json(
                413,
                {"error": "that note is %.1f MB; the page accepts up to 2 MB" % (length / 1048576.0)},
            )
            return

        audio = self._body()
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        suffix = AUDIO_TYPES.get(content_type)
        if suffix is None:
            self._json(415, {"error": "send audio as webm, ogg, wav, m4a or mp3, not " + (content_type or "nothing")})
            return

        if len(audio) < 1000:
            self._json(400, {"error": "that recording was empty"})
            return

        client = self.client_address[0]
        if not GUARD.allow(client):
            wait = GUARD.retry_after(client)
            self._json(429, {"error": "three notes every ten minutes is the limit here; try again in %d seconds" % wait})
            return

        path = os.path.join("/tmp", "kal-note-%s.%s" % (uuid.uuid4().hex, suffix))
        try:
            with open(path, "wb") as handle:
                handle.write(audio)
            answer = read_note(path)
        except ConfigError as error:
            self._json(200, {"error": str(error)})
            return
        except SpeechError as error:
            self._json(200, {"error": "Sarvam could not hear that note: " + str(error)})
            return
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

        session_id = uuid.uuid4().hex
        with SESSIONS_LOCK:
            SESSIONS[session_id] = {
                "goal": Goal(
                    action=answer["goal"]["action"],
                    subject=answer["goal"]["subject"],
                    reason=answer["goal"]["reason"],
                    months=list(answer["goal"]["months"]),
                    points=list(answer["goal"]["points"]),
                ),
                "state": answer["state"],
                "call_state": CallState(goal=answer["goal"]["sentence"]),
                "call": {"state": answer["state"]},
                "created": time.time(),
            }
        answer["session"] = session_id
        self._json(200, answer)

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


def main():
    sarvam_api_key()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("Kal on http://%s:%d" % (HOST, PORT))
    server.serve_forever()


if __name__ == "__main__":
    main()
