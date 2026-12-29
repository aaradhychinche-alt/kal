"""A page that records a real voice note and shows what Kal understood.

    export SARVAM_API_KEY=...
    python3 -m kal.web
    open http://127.0.0.1:8000

The microphone is real. The button opens it with getUserMedia, records with
MediaRecorder, and posts the audio to /api/run, which is the same pipeline the CLI
runs: Saaras hears the note twice (once in its own words, once in English), Prism
decides whether it needs a call at all, and the goal parser turns it into an
action, a subject and a reason. Nothing on this page is a recording of a previous
run; the sample is a file on disk, offered as a quiet corner link and labelled as
a sample where its answer appears.

Each visitor owns their state. The server sets a cookie on the first request and
keys every note, job and call to it, so two visitors on the same address never see
each other's note, and a fresh browser starts empty. Every note also becomes a job
on /jobs, and jobs are rung one at a time in the order they were left.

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
sent, only six notes are accepted per ten minutes per visitor, and the sample is a
file on disk rather than a fresh text-to-speech call each time. The cap is per
visitor and not per address, because on a host that puts every request behind one
proxy address a per-address cap is really one cap shared by everybody.
"""

# PROBE-20261229: can this file be pushed through the web editor at all?

import json
import os
import queue
import re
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
from .script import build_script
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
MAX_RUNS_PER_WINDOW = 6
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
    "dry-run": "Dry run, no number configured",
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

# One identity per visitor, carried in a cookie this server sets itself. A host
# that puts every request behind one proxy address cannot tell two visitors apart
# by address, so the cookie is the identity, and every piece of state below is
# keyed by it. Nothing here is ever read for a visitor other than its owner.
VISITOR_COOKIE = "kal_vid"
VISITORS = {}
VISITORS_LOCK = threading.RLock()

# Every note becomes a job. Jobs run one at a time, oldest first, in the order
# they were left, whoever left them.
JOBS = queue.Queue()
JOB_WORKER = {"started": False, "lock": threading.Lock()}


def visitor_record(visitor):
    """This visitor's own notes and jobs. Caller holds VISITORS_LOCK."""
    return VISITORS.setdefault(visitor, {"jobs": []})


def add_job(visitor, session_id, note, ask):
    """A note becomes a job the moment it is read, so its owner can follow it."""
    with VISITORS_LOCK:
        record = visitor_record(visitor)
        job = {
            "id": str(len(record["jobs"]) + 1),
            "session": session_id,
            "note": note,
            "ask": ask,
            "number": "",
            "status": "queued",
            "reason": "",
            "created": time.time(),
            "updated": time.time(),
        }
        record["jobs"].append(job)
    JOBS.put((visitor, job["id"]))
    start_worker()
    return dict(job)


def find_job(visitor, job_id):
    """Caller holds VISITORS_LOCK."""
    for job in (VISITORS.get(visitor) or {}).get("jobs", []):
        if job["id"] == job_id:
            return job
    return None


def set_job(visitor, job_id, **changes):
    if not job_id:
        return None
    with VISITORS_LOCK:
        job = find_job(visitor, job_id)
        if job is not None:
            job.update(changes)
            job["updated"] = time.time()
            return dict(job)
    return None


def start_worker():
    with JOB_WORKER["lock"]:
        if JOB_WORKER["started"]:
            return
        threading.Thread(target=work_queue, name="kal-jobs", daemon=True).start()
        JOB_WORKER["started"] = True


def work_queue():
    """One job at a time, oldest first. A bad job never stops the queue."""
    while True:
        visitor, job_id = JOBS.get()
        try:
            run_job(visitor, job_id)
        except Exception as error:  # noqa: BLE001 - the queue outlives one job
            set_job(visitor, job_id, status="failed", reason="the queue stopped on this job: %s" % error)
        finally:
            JOBS.task_done()


def run_job(visitor, job_id):
    """Ring the number for this job, or say honestly why it cannot be rung."""
    job = set_job(visitor, job_id, status="calling", reason="")
    if job is None:
        return
    status, answer = start_call(job["session"], job["number"])
    if status == 404:
        set_job(visitor, job_id, status="failed",
                reason="this note is no longer in memory on the server that took it")
        return
    if answer.get("state") == "dry-run":
        set_job(visitor, job_id, status="dry-run", reason=DRY_RUN_WHY, script=answer.get("script"))
        return
    if answer.get("blocked"):
        set_job(visitor, job_id, status="failed", reason=answer["blocked"])
        return
    if answer.get("state") == "failed":
        set_job(visitor, job_id, status="failed", reason=answer.get("error") or "the call failed")
        return
    set_job(visitor, job_id, status="calling", reason="the call is running")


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


DRY_RUN_WHY = "no phone line is connected to this workspace, so nothing was dialled"


def dry_run(state, goal):
    """No line to dial from: write the call out instead of failing at it.

    The ask is already understood, so the honest answer is the script the agent
    would speak, in order, built from this note. Nothing is dialled, no call is
    claimed, and no reference number is invented.
    """
    script = build_script(goal)
    with SESSIONS_LOCK:
        state.update({"state": "dry-run", "script": script.as_dict()})
    return 200, {"state": "dry-run", "dry_run": True, "script": script.as_dict(), "why": DRY_RUN_WHY}


def start_call(session_id, to_number=""):
    """Place the call for a ready note, or say exactly what is missing."""
    with SESSIONS_LOCK:
        session = SESSIONS.get(session_id)
        if session is None:
            return 404, {"error": "that note is not on this page any more"}
        goal = session["goal"]
        state = session["call"]

    # The line comes before the number: with no telephony connection there is no
    # call to place, whatever number is typed, so the button shows the call instead.
    if missing_voice_settings():
        return dry_run(state, goal)

    if not (to_number or "").strip():
        return 200, {"state": "ready", "blocked": "Tell Kal which number to ring: the company's number, in E.164."}
    try:
        to_number = e164(to_number)
    except CallError as error:
        return 200, {"state": "ready", "blocked": str(error)}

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
            owner = session.get("visitor", "")
            job_id = session.get("job", "")
        else:
            owner, job_id = "", ""
    if owner and job_id:
        set_job(
            owner,
            job_id,
            status="done" if report.connected else "failed",
            reason=report.outcome or report.status or ("the call came back" if report.connected else "the call did not connect"),
        )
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
    /* one timing scale and one easing curve, used everywhere on this page */
    --d1: 120ms; --d2: 220ms; --d3: 380ms; --d4: 640ms;
    --ease: cubic-bezier(.2, .65, .25, 1);
  }
  * { box-sizing: border-box; }
  #field { position: fixed; inset: 0; width: 100%; height: 100%; z-index: 0;
           pointer-events: none; }
  main, .strip { position: relative; z-index: 1; }
  .top { z-index: 1; }
  body { margin: 0; min-height: 100%; background: #0a0b0c; color: #eceff3;
         font: 16px/1.55 ui-sans-serif, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         -webkit-font-smoothing: antialiased; }
  .top { position: absolute; inset: 0 0 auto 0; padding: 26px 28px; display: flex;
         align-items: center; justify-content: space-between; pointer-events: none; }
  .mark { font-size: 11px; letter-spacing: .34em; text-transform: uppercase; color: #7d858f; }
  .top .corner { display: flex; align-items: center; gap: 20px; pointer-events: auto; }
  .top .corner a, .top .corner .quiet { font: inherit; font-size: 10px; letter-spacing: .22em;
         text-transform: uppercase; color: #4f565f; text-decoration: none; background: none;
         border: 0; border-radius: 0; padding: 0; height: auto; cursor: pointer;
         transition: color var(--d1) var(--ease); }
  .top .corner a:hover, .top .corner .quiet:hover { color: #aab2bb; background: none; border: 0; }
  .top .corner .quiet:active { background: none; transform: none; }
  .top .corner .quiet:focus-visible { outline: 1px solid #6f7b88; outline-offset: 3px; }
  .again { margin-top: 44px; display: flex; }
  .again button { height: 40px; padding: 0; border-color: transparent; color: var(--muted);
         letter-spacing: .18em; font-size: var(--t-2); }
  .again button:hover { color: var(--ink); border-color: transparent; background: transparent; }
  .again button:active { background: transparent; transform: none; }
  main { min-height: 100vh; min-height: 100dvh; display: flex; flex-direction: column;
         justify-content: flex-start; width: 100%; max-width: 640px; margin: 0 auto;
         padding: 132px 28px 152px;
         transition: max-width var(--d3) var(--ease), padding-top var(--d3) var(--ease); }
  body:not(.answered) main { padding-top: clamp(96px, 24vh, 208px); }
  body.answered main { max-width: 1080px; }
  h1 { margin: 0; font-size: var(--t4); font-weight: 400; letter-spacing: -.02em;
       line-height: 1.14; color: #f3f5f8; max-height: 3.2em; overflow: hidden;
       transition: opacity var(--d2) var(--ease), transform var(--d2) var(--ease),
                   max-height var(--d3) var(--ease); }
  .sub { margin: 14px 0 0; color: var(--muted); font-size: var(--t1); max-height: 3em;
         overflow: hidden; transition: opacity var(--d2) var(--ease),
         max-height var(--d3) var(--ease), margin var(--d3) var(--ease); }
  body[data-stage="listening"] #lede, body[data-stage="reading"] #lede { opacity: .38;
         transform: translateY(-6px); }
  body[data-stage="listening"] .sub, body[data-stage="reading"] .sub { opacity: .45; }
  body.answered #lede { opacity: 0; max-height: 0; transform: translateY(-10px); }
  body.answered #sub { opacity: 0; max-height: 0; margin-top: 0; }
  #status { border-top: 1px solid #171a1e; padding-top: 0; font-size: 11px;
            letter-spacing: .2em; text-transform: uppercase; color: #8b939e;
            opacity: 0; max-height: 0; overflow: hidden;
            transition: opacity var(--d2) var(--ease), max-height var(--d3) var(--ease),
                        padding-top var(--d3) var(--ease); }
  #status.on { opacity: 1; max-height: 200px; padding-top: 16px; }
  body.answered #status { font-size: 14px; letter-spacing: .16em; }
  #statusText { display: block; transition: font-size var(--d3) var(--ease); }
  .work { display: none; position: relative; height: 1px; margin-top: 16px; overflow: hidden;
          background: #14171a; }
  body[data-stage="reading"] .work { display: block; }
  .work::after { content: ""; position: absolute; top: 0; left: 0; width: 22%; height: 1px;
                 background: #aeb6c0; animation: travel 1500ms var(--ease) infinite; }
  @keyframes travel { from { transform: translateX(-100%); } to { transform: translateX(455%); } }
  #why { display: block; margin-top: 8px; font-size: 14px; letter-spacing: 0;
         text-transform: none; color: #6b7280; }
  #why:empty { display: none; }
  .line { margin-top: 28px; }
  .line .who { font-size: 11px; letter-spacing: .2em; text-transform: uppercase; color: #565e68; }
  .line .said { margin-top: 8px; font-size: var(--t2); line-height: 1.55; color: #a9b1ba; }
  .card { margin-top: 32px; border-top: 1px solid #171a1e; padding-top: 18px; }
  .card.hidden { display: none; }
  .label { font-size: 11px; letter-spacing: .2em; text-transform: uppercase; color: #565e68; }
  .rows { margin-top: 12px; display: grid; gap: 0 56px; }
  .row { display: grid; grid-template-columns: 84px 1fr; gap: 16px; padding: 9px 0;
         border-top: 1px solid #131619; font-size: 15px; }
  .row span:first-child { color: #6b7280; }
  .row span:last-child { color: #cfd5dc; }
  .points { list-style: none; margin: 14px 0 0; padding: 0; }
  .points li { padding: 13px 0; border-top: 1px solid #131619; font-size: var(--t2); color: var(--body);
               break-inside: avoid; }
  @media (min-width: 820px) {
    .rows { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .points { columns: 2; column-gap: 56px; }
    .line .said { font-size: 19px; max-width: 46em; }
    body.answered #status { font-size: 15px; }
  }
  @keyframes rise { from { opacity: 0; transform: translateY(7px); } to { opacity: 1; transform: none; } }
  .stage { animation: rise var(--d3) var(--ease) both; }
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
  .script .rows { grid-template-columns: minmax(0, 1fr); }
  .script .row { grid-template-columns: 108px 1fr; }
  .script-intro { margin-top: 12px; font-size: var(--t1); color: var(--body); }
  .script-foot { margin-top: 20px; font-size: 13px; color: #6b7280; }
  .level { display: flex; align-items: center; justify-content: center; width: 100%;
           max-width: 640px; height: 1px; margin: 0 auto 12px; opacity: 0;
           transition: opacity var(--d2) var(--ease); }
  .level span { display: block; width: 100%; height: 1px; background: #ece8e0;
                transform: scaleX(0); transform-origin: 50% 50%; }
  body[data-stage="listening"] .level { opacity: .85; }
  .strip { position: fixed; inset: auto 0 0 0; display: flex; flex-direction: column;
           gap: 0; align-items: center;
           padding: 14px 0 calc(14px + env(safe-area-inset-bottom));
           justify-content: center; transition: padding-top var(--d2) var(--ease);
           background: rgba(10, 11, 12, .9);
           -webkit-backdrop-filter: blur(20px) saturate(120%);
           backdrop-filter: blur(20px) saturate(120%); border-top: 1px solid #171a1e; }
  button { font: inherit; color: var(--body); background: transparent; border: 1px solid var(--line-strong);
           border-radius: 2px; padding: 0 20px; height: 50px; cursor: pointer;
           font-size: var(--t-1); letter-spacing: .18em; text-transform: uppercase;
           transition: background-color var(--d1) var(--ease), border-color var(--d1) var(--ease),
                       color var(--d1) var(--ease), transform var(--d1) var(--ease);
           -webkit-appearance: none; appearance: none; }
  button:active { transform: translateY(1px); }
  button:hover { border-color: #3b434c; color: var(--ink); }
  button:active { background: #101317; border-color: #3b434c; }
  button:focus-visible { outline: 1px solid #6f7b88; outline-offset: 3px; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  .strip-inner { display: flex; gap: 10px; align-items: center; justify-content: center;
                 width: 100%; max-width: 640px; padding: 0 28px; }
  .alts { display: flex; gap: 2px; align-items: center; }
  #record { background: #ece8e0; border-color: #cfc9bd; color: #0b0c0d; flex: 1; max-width: 260px;
            height: 52px; letter-spacing: .24em; font-weight: 500;
            display: grid; place-items: center; }
  #record .tag { grid-area: 1 / 1; opacity: 0; transform: translateY(3px);
                 transition: opacity var(--d2) var(--ease), transform var(--d2) var(--ease); }
  #record .tag.on { opacity: 1; transform: none; }
  #record:hover { background: #f7f4ee; border-color: #e2ddd3; color: #0b0c0d; }
  #record:active { background: #d9d2c5; border-color: #a9a29a; color: #0b0c0d; }
  #record:focus-visible { outline: 1px solid #f2f4f7; outline-offset: 3px; }
  #record.live { background: #f0c9c3; border-color: #b98c85; color: #241010; }
  #record.loading { background: #c9c4ba; border-color: #b6b0a5; color: #4a4740; }
  .strip .ghost { border-color: transparent; padding: 0 12px; color: var(--muted); }
  .strip .ghost:hover { color: var(--ink); border-color: transparent; background: transparent; }
  .strip .ghost:active { background: transparent; }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { transition-duration: 1ms !important;
                             animation-duration: 1ms !important;
                             animation-iteration-count: 1 !important; }
    .work { display: none !important; }
  }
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
    .script .row { grid-template-columns: 84px 1fr; }
    .line .said { font-size: 17px; }
  }
</style>
</head>
<body data-stage="idle">
<canvas id="field" aria-hidden="true"></canvas>
<header class="top"><span class="mark">Kal</span><span class="corner"><a href="/jobs">Calls</a><button id="sample" class="quiet" aria-label="Or try a sample note">Sample</button></span></header>
<main>
  <h1 id="lede">What are you putting off?</h1>
  <p class="sub" id="sub">Say it. Or send a photo of the list.</p>
  <div id="status" data-state="idle"><span id="statusText"></span><span id="why"></span></div>
  <div class="work" id="work" aria-hidden="true"></div>
  <div id="lines"></div>
  <div class="card hidden" id="card"></div>
  <div id="photoWrap"></div>
  <div id="callWrap"></div>
  <div id="againWrap"></div>
  <div class="err" id="err"></div>
</main>
<footer class="strip">
  <div class="level" id="level" aria-hidden="true"><span></span></div>
  <div class="strip-inner">
    <button id="record" aria-label="Record your note"><span class="tag on" data-tag="speak">Speak</span><span class="tag" data-tag="stop">Stop</span><span class="tag" data-tag="reading">Reading</span></button>
    <div class="alts">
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
const againWrap = document.getElementById('againWrap');
const errEl = document.getElementById('err');
const levelBar = document.querySelector('#level span');
const field = document.getElementById('field');

let recorder = null;
let chunks = [];
let timer = null;
let sessionId = null;
let lastResult = null;
let mic = null;

function setStage(name) {
  document.body.dataset.stage = name;
  if (name === 'reading') fieldLevel(0.35);
  else if (name === 'answered' || name === 'idle') fieldLevel(0);
  fieldAlphaTarget = (name === 'answered') ? 0.1 : 0.17;
  if (gl) startField();
}

function setLabel(which) {
  const tags = recordBtn.querySelectorAll('.tag');
  for (let i = 0; i < tags.length; i++) {
    tags[i].classList.toggle('on', tags[i].dataset.tag === which);
  }
}

// One stagger for the answer: verdict, transcript, ask, points, call block.
let revealStep = 0;
function reveal(el) {
  if (!el) return;
  el.classList.add('stage');
  el.style.animationDelay = (revealStep * 70) + 'ms';
  revealStep += 1;
}

function stageIn() {
  revealStep = 0;
  reveal(statusText);
  reveal(whyEl);
  const lines = linesEl.querySelectorAll('.line');
  for (let i = 0; i < lines.length; i++) reveal(lines[i]);
  const parts = cardEl.querySelectorAll('.label, .row, .points li');
  for (let i = 0; i < parts.length; i++) reveal(parts[i]);
  const call = callWrap.querySelectorAll('.label, input, button');
  for (let i = 0; i < call.length; i++) reveal(call[i]);
  const photo = photoWrap.querySelectorAll('.label, .points li');
  for (let i = 0; i < photo.length; i++) reveal(photo[i]);
}

// The background is the voice: a field of extruded columns in real perspective,
// drawn with WebGL. Flat and still with no sound, rising with the microphone
// while the note is spoken, settling once when the answer lands. Monochrome,
// matte, one ink, and quiet enough to sit under the text.
const FIELD_COLS = 14;
const FIELD_ROWS = 8;
const FIELD_GAP = 0.8;
const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
let gl = null;
let fieldProgram = null;
let fieldVerts = 0;
let fieldUniforms = null;
let fieldRunning = false;
let fieldLast = 0;
let fieldTime = 0;
let fieldLevelNow = 0;
let fieldLevelTarget = 0;
let fieldAlphaNow = 0.17;
let fieldAlphaTarget = 0.17;
const fieldHeights = new Float32Array(FIELD_COLS);
let fieldProj = null;
let meterAnalyser = null;
let meterData = null;
let meterTick = 0;
let levelBarShown = 0;
const fieldPointer = { x: 0, y: 0, tx: 0, ty: 0 };

const FIELD_VERT = [
  'attribute vec3 aPos;',
  'attribute vec3 aNormal;',
  'attribute float aCol;',
  'attribute float aRow;',
  'uniform mat4 uProj;',
  'uniform mat4 uView;',
  'uniform float uHeights[' + FIELD_COLS + '];',
  'uniform float uGap;',
  'uniform vec2 uCentre;',
  'varying float vLight;',
  'varying float vFade;',
  'void main() {',
  '  float seed = fract(sin(aCol * 12.9898 + aRow * 78.233) * 43758.5453);',
  '  float base = 0.07 + 0.19 * seed;',
  '  float h = base + uHeights[int(aCol)];',
  '  vec3 world = vec3(aPos.x * 0.62 + (aCol - uCentre.x) * uGap,',
  '                    aPos.y * h + h * 0.5,',
  '                    aPos.z * 0.62 + (aRow - uCentre.y) * uGap);',
  '  vec3 lightDir = normalize(vec3(-0.4, 0.82, 0.42));',
  '  float lambert = max(dot(normalize(aNormal), lightDir), 0.0);',
  '  vLight = 0.28 + 0.72 * lambert;',
  '  vec4 eye = uView * vec4(world, 1.0);',
  '  vFade = (1.0 - smoothstep(7.5, 17.0, length(eye.xyz))) * smoothstep(2.6, 5.0, length(eye.xyz));',
  '  gl_Position = uProj * eye;',
  '}'
].join(String.fromCharCode(10));

const FIELD_FRAG = [
  'precision mediump float;',
  'uniform vec3 uInk;',
  'uniform vec3 uBack;',
  'uniform float uAlpha;',
  'varying float vLight;',
  'varying float vFade;',
  'void main() {',
  '  gl_FragColor = vec4(mix(uBack, uInk * vLight, uAlpha * vFade), 1.0);',
  '}'
].join(String.fromCharCode(10));

function fieldShader(type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    gl.deleteShader(shader);
    return null;
  }
  return shader;
}

function mat4Perspective(fovy, aspect, near, far) {
  const f = 1 / Math.tan(fovy / 2);
  const nf = 1 / (near - far);
  return new Float32Array([
    f / aspect, 0, 0, 0,
    0, f, 0, 0,
    0, 0, (far + near) * nf, -1,
    0, 0, 2 * far * near * nf, 0
  ]);
}

function mat4LookAt(eye, target, up) {
  let zx = eye[0] - target[0], zy = eye[1] - target[1], zz = eye[2] - target[2];
  let len = Math.hypot(zx, zy, zz) || 1;
  zx /= len; zy /= len; zz /= len;
  let xx = up[1] * zz - up[2] * zy, xy = up[2] * zx - up[0] * zz, xz = up[0] * zy - up[1] * zx;
  len = Math.hypot(xx, xy, xz) || 1;
  xx /= len; xy /= len; xz /= len;
  const yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
  return new Float32Array([
    xx, yx, zx, 0,
    xy, yy, zy, 0,
    xz, yz, zz, 0,
    -(xx * eye[0] + xy * eye[1] + xz * eye[2]),
    -(yx * eye[0] + yy * eye[1] + yz * eye[2]),
    -(zx * eye[0] + zy * eye[1] + zz * eye[2]),
    1
  ]);
}

function fieldGeometry() {
  const faces = [
    { n: [0, 1, 0], v: [[-.5, .5, -.5], [.5, .5, -.5], [.5, .5, .5], [-.5, .5, -.5], [.5, .5, .5], [-.5, .5, .5]] },
    { n: [0, -1, 0], v: [[-.5, -.5, -.5], [.5, -.5, .5], [.5, -.5, -.5], [-.5, -.5, -.5], [-.5, -.5, .5], [.5, -.5, .5]] },
    { n: [0, 0, 1], v: [[-.5, -.5, .5], [.5, -.5, .5], [.5, .5, .5], [-.5, -.5, .5], [.5, .5, .5], [-.5, .5, .5]] },
    { n: [0, 0, -1], v: [[-.5, -.5, -.5], [.5, .5, -.5], [.5, -.5, -.5], [-.5, -.5, -.5], [-.5, .5, -.5], [.5, .5, -.5]] },
    { n: [1, 0, 0], v: [[.5, -.5, -.5], [.5, .5, -.5], [.5, .5, .5], [.5, -.5, -.5], [.5, .5, .5], [.5, -.5, .5]] },
    { n: [-1, 0, 0], v: [[-.5, -.5, -.5], [-.5, -.5, .5], [-.5, .5, .5], [-.5, -.5, -.5], [-.5, .5, .5], [-.5, .5, -.5]] }
  ];
  const positions = [];
  const normals = [];
  const cols = [];
  const rows = [];
  for (let c = 0; c < FIELD_COLS; c++) {
    for (let r = 0; r < FIELD_ROWS; r++) {
      for (let f = 0; f < faces.length; f++) {
        const face = faces[f];
        for (let i = 0; i < face.v.length; i++) {
          positions.push(face.v[i][0], face.v[i][1], face.v[i][2]);
          normals.push(face.n[0], face.n[1], face.n[2]);
          cols.push(c);
          rows.push(r);
        }
      }
    }
  }
  return {
    positions: new Float32Array(positions),
    normals: new Float32Array(normals),
    cols: new Float32Array(cols),
    rows: new Float32Array(rows),
    count: positions.length / 3
  };
}

function initField() {
  if (!field) return false;
  try {
    gl = field.getContext('webgl', { antialias: false, alpha: false, depth: true, powerPreference: 'low-power' });
  } catch (e) {
    gl = null;
  }
  if (!gl) {
    field.style.display = 'none';
    return false;
  }
  const vert = fieldShader(gl.VERTEX_SHADER, FIELD_VERT);
  const frag = fieldShader(gl.FRAGMENT_SHADER, FIELD_FRAG);
  if (!vert || !frag) {
    field.style.display = 'none';
    gl = null;
    return false;
  }
  fieldProgram = gl.createProgram();
  gl.attachShader(fieldProgram, vert);
  gl.attachShader(fieldProgram, frag);
  gl.linkProgram(fieldProgram);
  if (!gl.getProgramParameter(fieldProgram, gl.LINK_STATUS)) {
    field.style.display = 'none';
    gl = null;
    return false;
  }
  gl.useProgram(fieldProgram);

  const data = fieldGeometry();
  const bind = function (name, array, size) {
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, array, gl.STATIC_DRAW);
    const location = gl.getAttribLocation(fieldProgram, name);
    gl.enableVertexAttribArray(location);
    gl.vertexAttribPointer(location, size, gl.FLOAT, false, 0, 0);
  };
  bind('aPos', data.positions, 3);
  bind('aNormal', data.normals, 3);
  bind('aCol', data.cols, 1);
  bind('aRow', data.rows, 1);
  fieldVerts = data.count;

  fieldUniforms = {
    proj: gl.getUniformLocation(fieldProgram, 'uProj'),
    view: gl.getUniformLocation(fieldProgram, 'uView'),
    heights: gl.getUniformLocation(fieldProgram, 'uHeights'),
    gap: gl.getUniformLocation(fieldProgram, 'uGap'),
    centre: gl.getUniformLocation(fieldProgram, 'uCentre'),
    ink: gl.getUniformLocation(fieldProgram, 'uInk'),
    back: gl.getUniformLocation(fieldProgram, 'uBack'),
    alpha: gl.getUniformLocation(fieldProgram, 'uAlpha')
  };
  gl.uniform1f(fieldUniforms.gap, FIELD_GAP);
  gl.uniform2f(fieldUniforms.centre, (FIELD_COLS - 1) / 2, (FIELD_ROWS - 1) / 2);
  gl.uniform3f(fieldUniforms.ink, 0.93, 0.94, 0.96);
  gl.uniform3f(fieldUniforms.back, 0.039, 0.043, 0.047);
  gl.uniform1f(fieldUniforms.alpha, fieldAlphaNow);
  gl.enable(gl.DEPTH_TEST);
  gl.disable(gl.BLEND);

  field.addEventListener('webglcontextlost', function (event) {
    event.preventDefault();
    gl = null;
    field.style.display = 'none';
  });
  sizeField();
  renderField();
  return true;
}

function sizeField() {
  if (!gl) return;
  // A background at a few percent contrast does not need native pixels: render at
  // 65% of the CSS size and let the compositor scale it up. This is the biggest
  // single cost saving on a retina laptop.
  const scale = 0.55;
  field.width = Math.max(1, Math.floor(window.innerWidth * scale));
  field.height = Math.max(1, Math.floor(window.innerHeight * scale));
  fieldProj = null;
}

function renderField() {
  if (!gl || !fieldProgram) return;
  gl.viewport(0, 0, field.width, field.height);
  gl.clearColor(0.039, 0.043, 0.047, 1);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.useProgram(fieldProgram);

  const eye = [fieldPointer.x * 2.1, 5.2 + fieldPointer.y * 1.2, 10.2];
  gl.uniformMatrix4fv(fieldUniforms.view, false, mat4LookAt(eye, [0, 2.35, 0], [0, 1, 0]));
  if (!fieldProj) {
    const aspect = field.height ? field.width / field.height : 1;
    fieldProj = mat4Perspective(40 * Math.PI / 180, aspect, 0.1, 40);
    gl.uniformMatrix4fv(fieldUniforms.proj, false, fieldProj);
  }

  for (let c = 0; c < FIELD_COLS; c++) {
    const wave = 0.5 + 0.5 * Math.sin(fieldTime * 2.4 - c * 0.55);
    const shape = 0.45 + 0.55 * Math.sin(c * 0.42 + 0.8) * Math.sin(c * 0.42 + 0.8);
    fieldHeights[c] = fieldLevelNow * (0.3 + 1.6 * wave * shape);
  }
  gl.uniform1fv(fieldUniforms.heights, fieldHeights);
  gl.uniform1f(fieldUniforms.alpha, fieldAlphaNow);
  gl.drawArrays(gl.TRIANGLES, 0, fieldVerts);
}

function fieldTick(now) {
  const dt = Math.min(0.05, (now - fieldLast) / 1000 || 0.016);
  fieldLast = now;
  fieldTime += dt;
  if (meterAnalyser && (meterTick++ % 2 === 0)) {
    meterAnalyser.getByteTimeDomainData(meterData);
    let sum = 0;
    for (let i = 0; i < meterData.length; i++) {
      const v = (meterData[i] - 128) / 128;
      sum += v * v;
    }
    const rms = Math.min(1, Math.sqrt(sum / meterData.length) * 3.4);
    fieldLevelTarget = rms;
    const shown = Math.round((0.04 + rms * 0.96) * 100) / 100;
    if (Math.abs(shown - levelBarShown) > 0.015) {
      levelBar.style.transform = 'scaleX(' + shown + ')';
      levelBarShown = shown;
    }
  }
  fieldLevelNow += (fieldLevelTarget - fieldLevelNow) * Math.min(1, dt * 6);
  fieldAlphaNow += (fieldAlphaTarget - fieldAlphaNow) * Math.min(1, dt * 3);
  fieldPointer.x += (fieldPointer.tx - fieldPointer.x) * Math.min(1, dt * 4);
  fieldPointer.y += (fieldPointer.ty - fieldPointer.y) * Math.min(1, dt * 4);
  renderField();
  const busy = !!meterAnalyser ||
               Math.abs(fieldLevelTarget - fieldLevelNow) > 0.002 || fieldLevelTarget > 0.004 ||
               Math.abs(fieldAlphaTarget - fieldAlphaNow) > 0.002 ||
               Math.abs(fieldPointer.tx - fieldPointer.x) > 0.001 ||
               Math.abs(fieldPointer.ty - fieldPointer.y) > 0.001;
  if (busy) {
    window.requestAnimationFrame(fieldTick);
  } else {
    fieldRunning = false;
    renderField();
  }
}

function startField() {
  if (!gl || fieldRunning || calm.matches) return;
  fieldRunning = true;
  fieldLast = window.performance.now();
  window.requestAnimationFrame(fieldTick);
}

function fieldLevel(level) {
  if (!gl) return;
  if (calm.matches) {
    fieldLevelTarget = 0;
    fieldLevelNow = 0;
    renderField();
    return;
  }
  fieldLevelTarget = Math.max(0, Math.min(1, level));
  startField();
}

window.addEventListener('pointermove', function (event) {
  if (!gl || calm.matches) return;
  fieldPointer.tx = (event.clientX / window.innerWidth - 0.5) * 2;
  fieldPointer.ty = (event.clientY / window.innerHeight - 0.5) * 2;
  startField();
}, { passive: true });

window.addEventListener('resize', function () {
  sizeField();
  renderField();
});

function startMeter(stream) {
  if (calm.matches || !levelBar) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    mic = new AudioCtx();
    const source = mic.createMediaStreamSource(stream);
    const analyser = mic.createAnalyser();
    analyser.fftSize = 128;
    source.connect(analyser);
    meterData = new Uint8Array(analyser.fftSize);
    meterAnalyser = analyser;
    meterTick = 0;
    startField();
  } catch (e) {
    mic = null;
  }
}

function stopMeter() {
  meterAnalyser = null;
  meterData = null;
  if (mic) {
    try { mic.close(); } catch (e) { /* already closed */ }
    mic = null;
  }
  if (levelBar && levelBarShown !== 0) {
    levelBar.style.transform = 'scaleX(0)';
    levelBarShown = 0;
  }
}

function setStatus(state, text, why) {
  statusEl.dataset.state = state;
  statusText.textContent = text || '';
  whyEl.textContent = why || '';
  statusEl.classList.toggle('on', !!text);
}

function answered(on) {
  document.body.classList.toggle('answered', !!on);
  if (on) showAgain(); else againWrap.innerHTML = '';
}

// One way back to the empty page, in the same quiet voice as everything else.
function showAgain() {
  againWrap.innerHTML = '';
  const button = document.createElement('button');
  button.id = 'again';
  button.type = 'button';
  button.textContent = 'Start over';
  button.addEventListener('click', startOver);
  againWrap.appendChild(button);
}

function startOver() {
  if (watcher) { clearInterval(watcher); watcher = null; }
  sessionId = null;
  lastResult = null;
  stopMeter();
  clearOutput();
  busy(false);
  recordBtn.disabled = false;
  recordBtn.classList.remove('loading');
  setLabel('speak');
  setStage('idle');
  fieldLevel(0);
  recordBtn.focus();
}

function busy(on) {
  recordBtn.disabled = !!on;
  sampleBtn.disabled = !!on;
  photoBtn.disabled = !!on;
  setLabel(on ? 'reading' : 'speak');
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
  setStage('idle');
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
  input.placeholder = 'the company number, with country code';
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
  let data;
  try {
    const res = await fetch('/api/call', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session: sessionId, to: to || '' })
    });
    if (res.status === 404) {
      sessionId = null;
      clearOutput();
      return;
    }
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
  if (data.state === 'dry-run') {
    showDryRun(data.script);
    setStatus('dry-run', 'Dry run, no number configured',
      'no phone line is connected, so nothing was dialled. this is the script the agent would speak.');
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

// No line to dial from: show the call instead of an error. The steps are the
// agent's own lines, in the order it would speak them, and the label says plainly
// that this is a dry run.
function showDryRun(script) {
  callWrap.innerHTML = '';
  const card = document.createElement('div');
  card.className = 'card script';
  const label = document.createElement('div');
  label.className = 'label';
  label.textContent = 'dry run, no phone line connected';
  card.appendChild(label);
  const intro = document.createElement('div');
  intro.className = 'script-intro';
  intro.textContent = 'Nothing was dialled and no call was made. This is the script the agent would speak, in order.';
  card.appendChild(intro);
  const rows = document.createElement('div');
  rows.className = 'rows';
  const steps = (script && script.steps) || [];
  steps.forEach(function (step) {
    const row = document.createElement('div');
    row.className = 'row';
    const key = document.createElement('span');
    key.textContent = step.label || '';
    const value = document.createElement('span');
    value.textContent = step.text || '';
    row.appendChild(key);
    row.appendChild(value);
    rows.appendChild(row);
  });
  card.appendChild(rows);
  const foot = document.createElement('div');
  foot.className = 'script-foot';
  foot.textContent = 'A real call needs a phone line connected to the Voice Agents workspace; until one is, this button shows the call rather than pretending to make it.';
  card.appendChild(foot);
  callWrap.appendChild(card);
  const parts = callWrap.querySelectorAll('.label, .script-intro, .row, .script-foot');
  for (let i = 0; i < parts.length; i++) {
    parts[i].classList.add('stage');
    parts[i].style.animationDelay = (i * 40) + 'ms';
  }
  // The button sits above the answer, so bring the script into view: a press that
  // changes the status line off-screen reads as nothing happening.
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  card.scrollIntoView({ block: 'start', behavior: calm ? 'auto' : 'smooth' });
}

let watcher = null;

function watchSession() {
  if (watcher) clearInterval(watcher);
  if (!sessionId) return;
  watcher = setInterval(async function () {
    try {
      const res = await fetch('/api/state?session=' + encodeURIComponent(sessionId));
      if (res.status === 404) {
        clearInterval(watcher);
        watcher = null;
        sessionId = null;
        clearOutput();
        return;
      }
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
    if (res.status === 404) {
      sessionId = null;
      clearOutput();
      return;
    }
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
  setStage('reading');
  setStatus('reading', isSample ? 'Loading the sample' : 'Reading', isSample ? 'a sample note, through the same pipeline' : 'hearing it, deciding whether it needs a call');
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
    busy(false);
    setStage('idle');
    setStatus('failed', 'Nothing came back', String(e));
    return;
  }
  busy(false);
  if (data.error) {
    setStage('idle');
    setStatus('failed', 'Nothing came back', data.error);
    return;
  }
  sessionId = data.session;
  lastResult = data;
  answered(true);
  setStage('answered');
  if (data.transcript) addLine(data.transcript);
  goalCard(data.goal, isSample);
  if (data.state === 'ready') {
    setStatus('ready', 'Needs a call', 'Kal knows what to ask for');
    showCallButton();
  } else if (data.state === 'needs-detail') {
    setStatus('needs-detail', 'One detail missing', 'say what to do, and what it is about');
  } else {
    setStatus('not-a-call', 'Not a call', 'this reads as a note or a reminder');
  }
  watchSession();
  stageIn();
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
    stopMeter();
    recordBtn.classList.remove('live');
    setLabel('reading');
    const seconds = Math.floor((Date.now() - started) / 1000);
    // The final chunk is delivered just before stop; wait for it to be in hand
    // before the blob is built, or the end of the note is lost.
    setTimeout(function () {
      const blob = new Blob(chunks, { type: (recorder && recorder.mimeType) || 'audio/webm' });
      if (blob.size < 1000) {
        setLabel('speak');
        setStage('idle');
        setStatus('failed', 'Nothing recorded', 'the recording was empty; try again');
        return;
      }
      send(blob, false);
    }, 120);
  });
  // A chunk every half second, so a long note never depends on one buffer at the end.
  recorder.start(500);
  recordBtn.classList.add('live');
  setLabel('stop');
  setStage('listening');
  startMeter(stream);
  const started = Date.now();
  setStatus('recording', 'Recording', 'tap stop when you are done');
  timer = setInterval(function () {
    const seconds = Math.floor((Date.now() - started) / 1000);
    statusText.textContent = 'Recording ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  }, 250);
}

recordBtn.addEventListener('click', toggleRecording);

sampleBtn.addEventListener('click', async function () {
  setStatus('reading', 'Loading the sample', '');
  setStage('reading');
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
  busy(true);
  setStage('reading');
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
  answered(true);
  setStage('answered');
  setStatus('idle', 'Read from a photo', 'a photo is not a call; speak when you want one made');
  stageIn();
}

initField();
// A fresh load is always idle. The page only ever shows a note it ran itself, in
// this page's own memory, so a reload never resurrects a note the server has
// forgotten and never shows a stranger an error.
clearOutput();
</script>
</body>
</html>
"""


JOBS_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0a0b0c">
<title>Kal calls</title>
<style>
  :root { --bg: #0a0b0c; --ink: #f2f4f7; --body: #cfd5dc; --muted: #79818b;
          --faint: #565e68; --line: #171a1e;
          --d1: 120ms; --d2: 220ms; --ease: cubic-bezier(.2, .65, .25, 1); }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: #eceff3;
         font: 16px/1.55 ui-sans-serif, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
         -webkit-font-smoothing: antialiased; }
  .top { padding: 26px 28px; display: flex; align-items: center; justify-content: space-between; }
  .mark { font-size: 11px; letter-spacing: .34em; text-transform: uppercase; color: #7d858f; }
  .top a { font-size: 10px; letter-spacing: .22em; text-transform: uppercase;
           color: #4f565f; text-decoration: none; transition: color var(--d1) var(--ease); }
  .top a:hover { color: #aab2bb; }
  main { max-width: 880px; margin: 0 auto; padding: 40px 28px 120px; }
  h1 { margin: 0; font-size: clamp(26px, 4.4vw, 36px); font-weight: 400;
       letter-spacing: -.02em; color: #f3f5f8; }
  .sub { margin: 12px 0 0; color: var(--muted); font-size: 15px; max-width: 48em; }
  .jobs { margin-top: 44px; border-top: 1px solid var(--line); }
  .job { border-bottom: 1px solid #131619; padding: 20px 0; display: grid;
         grid-template-columns: 56px 1fr; gap: 18px; animation: rise 260ms var(--ease) both; }
  .num { font-size: 11px; letter-spacing: .2em; text-transform: uppercase;
         color: var(--faint); padding-top: 3px; }
  .label { font-size: 11px; letter-spacing: .2em; text-transform: uppercase; color: #565e68; }
  .status { font-size: 11px; letter-spacing: .2em; text-transform: uppercase; color: #8b939e; }
  .status[data-s="failed"] { color: #c8746a; }
  .status[data-s="done"] { color: #aab2bb; }
  .status[data-s="dry-run"] { color: #8b939e; }
  .job .script-rows { grid-template-columns: minmax(0, 1fr); }
  .when { color: var(--faint); font-size: 12px; margin-left: 10px; letter-spacing: .04em;
          text-transform: none; }
  .note { margin-top: 8px; font-size: 17px; color: var(--body); }
  .rows { margin-top: 12px; display: grid; gap: 0 40px; }
  .row { display: grid; grid-template-columns: 84px 1fr; gap: 14px; padding: 7px 0;
         border-top: 1px solid #131619; font-size: 14px; }
  .row span:first-child { color: #6b7280; }
  .row span:last-child { color: var(--body); }
  .empty { padding: 28px 0; color: var(--faint); font-size: 15px; }
  @keyframes rise { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
  @media (prefers-reduced-motion: reduce) { * { animation-duration: 1ms !important; } }
  @media (min-width: 820px) { .rows { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 520px) { main { padding: 24px 20px 96px; } .top { padding: 20px; } }
</style>
</head>
<body>
<header class="top"><span class="mark">Kal</span><a href="/">Leave a note</a></header>
<main>
  <h1>Calls</h1>
  <p class="sub">Every note becomes a job. They run one at a time, in the order they were left.
     This page shows only the notes left in this browser.</p>
  <div class="jobs" id="jobs"><div class="empty">Nothing yet.</div></div>
</main>
<script>
const list = document.getElementById('jobs');
let shown = '';

function when(stamp) {
  if (!stamp) return '';
  const date = new Date(stamp * 1000);
  return date.toLocaleString([], { hour: '2-digit', minute: '2-digit', day: '2-digit', month: 'short' });
}

function render(jobs) {
  const signature = JSON.stringify(jobs);
  if (signature === shown) return;
  shown = signature;
  list.innerHTML = '';
  if (!jobs.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'Nothing yet. Leave a note and it appears here.';
    list.appendChild(empty);
    return;
  }
  jobs.slice().reverse().forEach(function (job) {
    const row = document.createElement('div');
    row.className = 'job';
    const num = document.createElement('div');
    num.className = 'num';
    num.textContent = '#' + job.id;
    const body = document.createElement('div');
    const status = document.createElement('div');
    status.className = 'status';
    status.dataset.s = job.status || '';
    status.textContent = job.status === 'dry-run' ? 'dry run' : (job.status || 'queued');
    const stamp = document.createElement('span');
    stamp.className = 'when';
    stamp.textContent = when(job.created);
    status.appendChild(stamp);
    body.appendChild(status);
    const note = document.createElement('div');
    note.className = 'note';
    note.textContent = job.note || '';
    body.appendChild(note);
    const grid = document.createElement('div');
    grid.className = 'rows';
    [['the ask', job.ask], ['ringing', job.number || 'no number yet'], ['reason', job.reason]]
      .forEach(function (pair) {
        if (!pair[1]) return;
        const line = document.createElement('div');
        line.className = 'row';
        const key = document.createElement('span');
        key.textContent = pair[0];
        const value = document.createElement('span');
        value.textContent = pair[1];
        line.appendChild(key);
        line.appendChild(value);
        grid.appendChild(line);
      });
    body.appendChild(grid);
    const steps = (job.script && job.script.steps) || [];
    if (steps.length) {
      const head = document.createElement('div');
      head.className = 'label';
      head.style.marginTop = '18px';
      head.textContent = 'what it would say';
      body.appendChild(head);
      const script = document.createElement('div');
      script.className = 'rows script-rows';
      steps.forEach(function (step) {
        const line = document.createElement('div');
        line.className = 'row';
        const key = document.createElement('span');
        key.textContent = step.label || '';
        const value = document.createElement('span');
        value.textContent = step.text || '';
        line.appendChild(key);
        line.appendChild(value);
        script.appendChild(line);
      });
      body.appendChild(script);
    }
    row.appendChild(num);
    row.appendChild(body);
    list.appendChild(row);
  });
}

async function load() {
  try {
    const res = await fetch('/api/jobs', { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    render(data.jobs || []);
  } catch (e) { /* keep trying */ }
}

load();
setInterval(load, 3000);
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
        visitor = getattr(self, "_new_visitor", "")
        if visitor:
            self.send_header(
                "Set-Cookie",
                "%s=%s; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax" % (VISITOR_COOKIE, visitor),
            )
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload), "application/json")

    def _visitor(self):
        """Who this is: the cookie if they have one, a fresh identity if not.

        The identity is set once and kept for a year. Two visitors on the same
        proxy address have different cookies, which is the only thing that keeps
        one visitor's note out of another's page.
        """
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == VISITOR_COOKIE and re.fullmatch(r"[0-9a-f]{32}", value or ""):
                return value
        visitor = uuid.uuid4().hex
        self._new_visitor = visitor
        return visitor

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
        if parsed.path == "/jobs":
            self._send(200, JOBS_PAGE, "text/html; charset=utf-8")
            return
        if parsed.path == "/api/jobs":
            visitor = self._visitor()
            with VISITORS_LOCK:
                jobs = [dict(job) for job in (VISITORS.get(visitor) or {}).get("jobs", [])]
            self._json(200, {"jobs": jobs})
            return
        if parsed.path == "/api/state":
            session_id = (parse_qs(parsed.query).get("session") or [""])[0]
            visitor = self._visitor()
            with SESSIONS_LOCK:
                session = SESSIONS.get(session_id)
                if session is None or session.get("visitor") != visitor:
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
            visitor = self._visitor()
            session_id = str(body.get("session") or "")
            to_number = str(body.get("to") or "")
            with SESSIONS_LOCK:
                session = SESSIONS.get(session_id)
                owned = session is not None and session.get("visitor") == visitor
                job_id = (session or {}).get("job", "")
            if not owned:
                self._json(404, {"error": "that note is not on this page any more"})
                return
            status, answer = start_call(session_id, to_number)
            if job_id:
                if answer.get("state") == "dry-run":
                    set_job(visitor, job_id, number=to_number, status="dry-run",
                            reason=DRY_RUN_WHY, script=answer.get("script"))
                elif answer.get("blocked"):
                    set_job(visitor, job_id, number=to_number, status="failed", reason=answer["blocked"])
                elif answer.get("state") == "failed":
                    set_job(visitor, job_id, number=to_number, status="failed",
                            reason=answer.get("error") or "the call failed")
                elif answer.get("state") == "calling":
                    set_job(visitor, job_id, number=to_number, status="calling",
                            reason="the call is running")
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
            visitor = self._visitor()
            if not GUARD.allow(visitor):
                wait = GUARD.retry_after(visitor)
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

        visitor = self._visitor()
        if not GUARD.allow(visitor):
            wait = GUARD.retry_after(visitor)
            self._json(429, {"error": "six notes every ten minutes is the limit here; try again in %d seconds" % wait})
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
                "visitor": visitor,
                "job": "",
            }
        job = add_job(visitor, session_id, answer["transcript"]["primary"], answer["goal"]["sentence"])
        with SESSIONS_LOCK:
            SESSIONS[session_id]["job"] = job["id"]
        answer["session"] = session_id
        answer["job"] = job["id"]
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
