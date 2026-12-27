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
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kal</title>
<style>
  :root { --ink: #eef2f7; --muted: #94a0af; --accent: #6fe39a; --line: #262e3a;
          --card: #11151c; --amber: #ffcf70; --red: #ff9b8a; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #0b0e13; color: var(--ink);
         font: 17px/1.45 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
  .wrap { max-width: 520px; margin: 0 auto; padding: 26px 22px 48px; }
  .mark { font-weight: 700; font-size: 20px; letter-spacing: .01em; }
  .rule { height: 1px; background: var(--line); margin: 14px 0 28px; }
  h1 { font-size: 30px; line-height: 1.18; margin: 0 0 10px; letter-spacing: -.01em; }
  .sub { color: var(--muted); margin: 0 0 24px; }
  button { width: 100%; border: 0; border-radius: 14px; padding: 18px 20px;
           font: 600 18px/1 inherit; color: #0a1410; background: var(--accent); cursor: pointer; }
  button.quiet { background: transparent; color: var(--muted); border: 1px solid var(--line);
                 font-weight: 500; font-size: 15px; padding: 13px 18px; margin-top: 10px; }
  button:disabled { opacity: .5; cursor: default; }
  .status { display: flex; align-items: center; gap: 10px; margin: 22px 0 6px; min-height: 30px;
            font-size: 17px; font-weight: 600; }
  .status .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--muted); flex: none; }
  .status[data-state="recording"] .dot { background: var(--red); animation: pulse .9s ease-in-out infinite; }
  .status[data-state="reading"] .dot { background: var(--amber); animation: pulse 1.1s ease-in-out infinite; }
  .status[data-state="ready"] .dot, .status[data-state="completed"] .dot { background: var(--accent); }
  .status[data-state="needs-detail"] .dot { background: var(--amber); }
  .status[data-state="not-a-call"] .dot { background: var(--muted); }
  .status[data-state="failed"] .dot { background: var(--red); }
  @keyframes pulse { 0%, 100% { opacity: .3; } 50% { opacity: 1; } }
  .why { color: var(--muted); font-size: 14px; margin: 0 0 6px; min-height: 20px; }
  .lines { margin: 6px 0 0; }
  .line { padding: 12px 0; border-bottom: 1px solid var(--line); }
  .line .said { font-size: 20px; }
  .line .en { color: var(--muted); font-size: 15px; margin-top: 6px; }
  .line .who { color: var(--muted); font-size: 12px; text-transform: lowercase; }
  .card { margin-top: 22px; background: var(--card); border: 1px solid var(--line);
          border-radius: 16px; padding: 18px; }
  .card.hidden { display: none; }
  .label { color: var(--muted); font-size: 13px; margin-bottom: 6px; }
  .row { display: flex; justify-content: space-between; gap: 18px; padding: 8px 0; font-size: 16px; }
  .row + .row { border-top: 1px solid var(--line); }
  .row span:first-child { color: var(--muted); }
  .row span:last-child { text-align: right; }
  .points { margin: 6px 0 0; padding-left: 20px; }
  .points li { padding: 6px 0; font-size: 16px; line-height: 1.4; }
  .badge { display: inline-block; margin-top: 14px; border-radius: 999px; padding: 8px 15px;
           font-size: 14px; font-weight: 700; background: var(--accent); color: #0a1410; }
  .badge.amber { background: var(--amber); }
  .badge.grey { background: #2a3340; color: var(--muted); }
  .err { margin-top: 16px; color: var(--red); font-size: 15px; white-space: pre-wrap; }
  .hint { margin-top: 8px; color: var(--muted); font-size: 13px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="mark">Kal</div>
  <div class="rule"></div>
  <h1>The call you keep avoiding.</h1>
  <p class="sub">Leave one voice note. Kal works out what you want before it dials.</p>

  <button id="record">Record your note</button>
  <button id="sample" class="quiet">Or try a sample note (not your voice)</button>
  <button id="photo" class="quiet">Or send a photo of a handwritten list</button>
  <input type="file" id="photoFile" accept="image/*,application/pdf" hidden>
  <div id="photoWrap"></div>

  <div class="status" id="status" data-state="idle"><span class="dot"></span><span id="statusText">Nothing recorded yet</span></div>
  <p class="why" id="why"></p>

  <div class="lines" id="lines"></div>
  <div class="card hidden" id="card"></div>
  <div id="callWrap"></div>
  <div class="err" id="err"></div>
</div>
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
  statusText.textContent = text;
  whyEl.textContent = why || '';
}

function clearOutput() {
  linesEl.innerHTML = '';
  cardEl.className = 'card hidden';
  cardEl.innerHTML = '';
  callWrap.innerHTML = '';
  photoWrap.innerHTML = '';
  errEl.textContent = '';
}

function addLine(transcript) {
  const el = document.createElement('div');
  el.className = 'line';
  const who = document.createElement('div');
  who.className = 'who';
  who.textContent = 'you said, in ' + (transcript.primary_label || 'the note language');
  const said = document.createElement('div');
  said.className = 'said';
  said.textContent = transcript.primary || '';
  el.appendChild(who);
  el.appendChild(said);
  linesEl.appendChild(el);
}

function goalCard(goal, prism, isSample) {
  const rows = [
    ['action', goal.action || 'unclear'],
    ['about', goal.subject || 'unclear'],
    ['because', goal.reason || 'not said'],
    ['month', (goal.months || []).join(', ') || 'none'],
  ];
  const points = goal.points || [];
  cardEl.className = 'card';
  cardEl.innerHTML = '<div class="label">what Kal understood' + (isSample ? ' (sample note)' : '') + '</div>' +
    rows.map(function () { return '<div class="row"><span></span><span></span></div>'; }).join('');
  const cells = cardEl.querySelectorAll('.row');
  rows.forEach(function (pair, i) {
    cells[i].firstChild.textContent = pair[0];
    cells[i].lastChild.textContent = pair[1];
  });
  if (points.length) {
    const head = document.createElement('div');
    head.className = 'label';
    head.style.marginTop = '16px';
    head.textContent = 'every point Kal heard (' + points.length + ')';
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
  if (prism && prism.verdict) {
    const pct = Math.round((prism.callable || 0) * 100);
    const badge = document.createElement('div');
    badge.className = 'badge' + (prism.verdict === 'call' ? '' : (prism.verdict === 'ask' ? ' amber' : ' grey'));
    badge.textContent = prism.verdict === 'call'
      ? 'Prism: this needs a call (' + pct + '%)'
      : (prism.verdict === 'ask' ? 'Prism: not sure, one detail missing (' + pct + '%)' : 'Prism: not a call (' + pct + '%)');
    cardEl.appendChild(badge);
  }
}

function showCallButton() {
  callWrap.innerHTML = '';
  const label = document.createElement('div');
  label.className = 'label';
  label.textContent = 'the number to ring';
  label.style.marginTop = '18px';
  const input = document.createElement('input');
  input.type = 'tel';
  input.id = 'to';
  input.placeholder = '+918041234567';
  input.style.cssText = 'width:100%;margin-top:6px;padding:14px 16px;border-radius:12px;' +
    'border:1px solid #262e3a;background:#11151c;color:#eef2f7;font:16px/1 inherit;';
  const button = document.createElement('button');
  button.textContent = 'Place the call';
  button.style.marginTop = '10px';
  button.addEventListener('click', function () { placeCall(button, input.value); });
  callWrap.appendChild(label);
  callWrap.appendChild(input);
  callWrap.appendChild(button);
}

async function placeCall(button, to) {
  if (!sessionId) return;
  button.disabled = true;
  setStatus('calling', 'Calling', 'ringing the company now');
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
    setStatus('calling', 'Calling', 'the call is running; the outcome arrives when it ends');
    pollCall();
    return;
  }
  if (data.blocked) {
    setStatus('ready', 'Ready to call', data.blocked);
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
          data.reference ? 'Reference: ' + data.reference : (data.outcome || ''));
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
      const line = data.reference ? 'Reference: ' + data.reference : (data.outcome || '');
      setStatus(data.state, data.state === 'completed' ? 'Call completed' : 'Could not call', line);
      return;
    }
  } catch (e) { /* keep waiting */ }
  setTimeout(pollCall, 3000);
}

async function send(blob, isSample) {
  clearOutput();
  setStatus('reading', 'Reading the note', isSample ? 'a sample note, sent through the same pipeline' : 'hearing it, deciding whether it needs a call');
  recordBtn.disabled = true;
  sampleBtn.disabled = true;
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
    recordBtn.disabled = false;
    sampleBtn.disabled = false;
    return;
  }
  recordBtn.disabled = false;
  sampleBtn.disabled = false;
  if (data.error) {
    setStatus('failed', 'Nothing came back', data.error);
    return;
  }
  sessionId = data.session;
  if (data.transcript) addLine(data.transcript);
  goalCard(data.goal, data.prism, isSample);
  watchSession();
  if (data.state === 'ready') {
    setStatus('ready', 'Ready to call', 'Kal knows what the call is for');
    showCallButton();
  } else if (data.state === 'needs-detail') {
    setStatus('needs-detail', 'Needs one more detail', 'say what to do about it and what it is about');
  } else {
    setStatus('not-a-call', 'Not a call', 'this reads as a note or a reminder, not something to ring about');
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
    setStatus('failed', 'No microphone', 'the browser did not give the microphone: ' + e.name +
      '. Try the sample note instead.');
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
    recordBtn.textContent = 'Record your note';
    const seconds = Math.floor((Date.now() - started) / 1000);
    // The final chunk is delivered just before stop; wait for it to be in hand
    // before the blob is built, or the end of the note is lost.
    setTimeout(function () {
      const blob = new Blob(chunks, { type: (recorder && recorder.mimeType) || 'audio/webm' });
      if (blob.size < 1000) {
        setStatus('failed', 'Nothing recorded', 'the recording was empty; try again');
        return;
      }
      setStatus('reading', 'Reading the note',
        'recorded ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') +
        ', ' + Math.round(blob.size / 1024) + ' KB');
      send(blob, false);
    }, 120);
  });
  // A chunk every half second, so a long note never depends on one buffer at the end.
  recorder.start(500);
  recordBtn.textContent = 'Stop and send';
  const started = Date.now();
  setStatus('recording', 'Recording', 'tap stop when you are done');
  timer = setInterval(function () {
    const seconds = Math.floor((Date.now() - started) / 1000);
    statusText.textContent = 'Recording ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  }, 250);
}

photoBtn.addEventListener('click', function () { photoFile.click(); });

photoFile.addEventListener('change', function () {
  const file = photoFile.files && photoFile.files[0];
  photoFile.value = '';
  if (file) sendPhoto(file);
});

async function sendPhoto(file) {
  clearOutput();
  photoBtn.disabled = true;
  const note = document.createElement('div');
  note.className = 'label';
  note.style.marginTop = '16px';
  note.textContent = 'reading the photo…';
  photoWrap.appendChild(note);
  let data;
  try {
    const res = await fetch('/api/photo', {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file
    });
    data = await res.json();
  } catch (e) {
    note.textContent = 'the photo did not go through: ' + e;
    photoBtn.disabled = false;
    return;
  }
  photoBtn.disabled = false;
  photoWrap.innerHTML = '';
  if (data.error) {
    const bad = document.createElement('div');
    bad.className = 'err';
    bad.textContent = data.error;
    photoWrap.appendChild(bad);
    return;
  }
  const card = document.createElement('div');
  card.className = 'card';
  card.style.marginTop = '16px';
  const head = document.createElement('div');
  head.className = 'label';
  head.textContent = 'what the photo said (' + data.tasks.length + ')';
  card.appendChild(head);
  const list = document.createElement('ul');
  list.className = 'points';
  data.tasks.forEach(function (task) {
    const item = document.createElement('li');
    const line = document.createElement('div');
    line.textContent = [task.action, task.subject].filter(Boolean).join(' ') || 'unclear';
    item.appendChild(line);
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
  setStatus('idle', 'Read the photo', 'a photo is not a call; record a note when you want one made');
}

recordBtn.addEventListener('click', toggleRecording);

sampleBtn.addEventListener('click', async function () {
  setStatus('reading', 'Loading the sample', '');
  try {
    const res = await fetch('/sample.wav');
    if (!res.ok) throw new Error('no sample file');
    const blob = await res.blob();
    send(new Blob([blob], { type: 'audio/wav' }), true);
  } catch (e) {
    setStatus('failed', 'No sample', String(e));
  }
});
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
