"""A small local page for Kal: one button, one voice note, the real Sarvam calls.

    export SARVAM_API_KEY=...
    python3 -m kal.web
    open http://127.0.0.1:8000

The page posts to /api/run, which sends the sample voice note to Saaras twice:
once for the Hindi words and once for the English, then hands the English to the
same goal parser the CLI uses. Nothing here is stubbed; without a key the page
shows the same plain error the CLI prints.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import languages
from .config import ConfigError, sarvam_api_key
from .goal import is_actionable, parse_goal
from .speech import SpeechError, transcribe
from .voice import VoiceError, speak

SAMPLE = "मेरा ब्रॉडबैंड कैंसिल करो, राउटर रोज़ बंद हो जाता है, मैं जनवरी का पैसा नहीं दूँगा।"
SAMPLE_AUDIO = os.environ.get("KAL_SAMPLE_AUDIO", "/tmp/kal-sample.wav")
HOST = os.environ.get("KAL_HOST", "127.0.0.1")
PORT = int(os.environ.get("KAL_PORT", "8000"))

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kal</title>
<style>
  :root { --ink: #eef2f7; --muted: #94a0af; --accent: #6fe39a; --line: #262e3a; --card: #11151c; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #0b0e13; color: var(--ink);
         font: 17px/1.45 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
  .wrap { max-width: 520px; margin: 0 auto; padding: 28px 22px 48px; }
  .mark { font-weight: 700; font-size: 20px; letter-spacing: .01em; }
  .rule { height: 1px; background: var(--line); margin: 14px 0 34px; }
  h1 { font-size: 30px; line-height: 1.2; margin: 0 0 10px; letter-spacing: -.01em; }
  .sub { color: var(--muted); margin: 0 0 30px; }
  button { width: 100%; border: 0; border-radius: 14px; padding: 18px 20px;
           font: 600 18px/1 inherit; color: #0a1410; background: var(--accent); cursor: pointer; }
  button:disabled { opacity: .55; cursor: default; }
  .state { display: flex; align-items: center; gap: 10px; height: 26px; margin: 22px 0 4px;
           color: var(--muted); font-size: 15px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--accent); opacity: 0; }
  .state.on .dot { opacity: 1; animation: pulse 1s ease-in-out infinite; }
  @keyframes pulse { 0%, 100% { opacity: .25; } 50% { opacity: 1; } }
  .lines { margin: 8px 0 0; }
  .line { padding: 12px 0; border-bottom: 1px solid var(--line); opacity: 0; transition: opacity .18s ease; }
  .line.on { opacity: 1; }
  .hi { font-size: 21px; }
  .en { color: var(--muted); font-size: 15px; margin-top: 4px; }
  .card { margin-top: 26px; background: var(--card); border: 1px solid var(--line);
          border-radius: 16px; padding: 20px; opacity: 0; transition: opacity .2s ease; }
  .card.on { opacity: 1; }
  .label { color: var(--muted); font-size: 13px; text-transform: lowercase; }
  .row { display: flex; justify-content: space-between; gap: 18px; padding: 9px 0; font-size: 16px; }
  .row + .row { border-top: 1px solid var(--line); }
  .row span:first-child { color: var(--muted); }
  .row span:last-child { text-align: right; }
  .ready { display: inline-block; margin-top: 16px; background: var(--accent); color: #0a1410;
           font-weight: 700; font-size: 14px; padding: 9px 16px; border-radius: 999px; }
  .err { margin-top: 22px; color: #ff9b8a; font-size: 15px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="mark">Kal</div>
  <div class="rule"></div>
  <h1>The call you keep avoiding.</h1>
  <p class="sub">Leave one voice note. Kal works out what you want before it dials.</p>
  <button id="go">Record your complaint</button>
  <div class="state" id="state"><span class="dot"></span><span id="stateText"></span></div>
  <div class="lines" id="lines"></div>
  <div class="card" id="card"></div>
  <div class="err" id="err"></div>
</div>
<script>
const go = document.getElementById('go');
const state = document.getElementById('state');
const stateText = document.getElementById('stateText');
const linesEl = document.getElementById('lines');
const card = document.getElementById('card');
const err = document.getElementById('err');

function line(hi, en) {
  const el = document.createElement('div');
  el.className = 'line';
  el.innerHTML = '<div class="hi"></div><div class="en"></div>';
  el.firstChild.textContent = hi;
  el.lastChild.textContent = en;
  linesEl.appendChild(el);
  requestAnimationFrame(() => el.classList.add('on'));
}

function goalCard(goal) {
  const rows = [
    ['action', goal.action || 'unclear'],
    ['about', goal.subject || 'unclear'],
    ['because', goal.reason || 'not said'],
    ['month', (goal.months || []).join(', ') || 'none'],
  ];
  card.innerHTML = '<div class="label">understood</div>' +
    rows.map(([k, v]) => '<div class="row"><span>' + k + '</span><span></span></div>').join('') +
    (goal.ready ? '<div class="ready">ready to call</div>' : '<div class="err">not enough to call yet</div>');
  const cells = card.querySelectorAll('.row span:last-child');
  rows.forEach(([, v], i) => { cells[i].textContent = v; });
  requestAnimationFrame(() => card.classList.add('on'));
}

go.addEventListener('click', async () => {
  go.disabled = true;
  err.textContent = '';
  stateText.textContent = 'listening';
  state.classList.add('on');
  const started = fetch('/api/run', { method: 'POST' });
  const audio = new Audio('/audio.wav');
  try {
    await audio.play();
    await new Promise((done) => { audio.onended = done; audio.onerror = done; });
  } catch (e) {
    stateText.textContent = 'no audio file to play';
  }
  stateText.textContent = 'reading it back';
  let data;
  try {
    const res = await started;
    data = await res.json();
  } catch (e) {
    state.classList.remove('on');
    err.textContent = 'Sarvam did not answer: ' + e;
    go.disabled = false;
    return;
  }
  if (data.error) {
    state.classList.remove('on');
    err.textContent = data.error;
    go.disabled = false;
    return;
  }
  state.classList.remove('on');
  stateText.textContent = '';
  for (const pair of data.lines) {
    line(pair.hi, pair.en);
    await new Promise((done) => setTimeout(done, 260));
  }
  goalCard(data.goal);
});

go.focus();
</script>
</body>
</html>
"""


def sample_audio():
    """The voice note the page plays: made once by Bulbul, then kept on disk."""
    if os.path.exists(SAMPLE_AUDIO):
        return SAMPLE_AUDIO
    spoken = speak(SAMPLE)
    return spoken.save(SAMPLE_AUDIO)


def split_lines(hindi, english):
    """Pair the Hindi clauses with the English sentences, in order."""
    hi_parts = [part.strip(" ।,") for part in hindi.replace("।", ",").split(",")]
    en_parts = [part.strip(" .") for part in english.replace(".", "|").split("|")]
    hi_parts = [part for part in hi_parts if part]
    en_parts = [part for part in en_parts if part]
    pairs = []
    for index, part in enumerate(hi_parts):
        pairs.append({"hi": part, "en": en_parts[index] if index < len(en_parts) else ""})
    return pairs


def run_once(audio_path):
    """Two real calls to Saaras and one parse, exactly what the CLI does."""
    sarvam_api_key()
    hindi = transcribe(audio_path, mode="transcribe")
    english = transcribe(audio_path, mode="translate")
    goal = parse_goal(english.text)
    speaking, fell_back = languages.answer_language(hindi.language)
    return {
        "hindi": hindi.text,
        "english": english.text,
        "lines": split_lines(hindi.text, english.text),
        "language": {
            "heard": hindi.language,
            "heard_name": languages.describe(hindi.language),
            "answer": speaking.code,
            "answer_name": speaking.name,
            "partial": fell_back,
        },
        "goal": {
            "action": goal.action,
            "subject": goal.subject,
            "reason": goal.reason,
            "months": goal.months,
            "ready": is_actionable(goal),
        },
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "Kal"

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path == "/audio.wav":
            try:
                path = sample_audio()
            except (VoiceError, ConfigError) as error:
                self._send(503, str(error).encode("utf-8"), "text/plain; charset=utf-8")
                return
            with open(path, "rb") as handle:
                self._send(200, handle.read(), "audio/wav")
            return
        self._send(404, b"not here", "text/plain; charset=utf-8")

    def do_POST(self):
        if self.path != "/api/run":
            self._send(404, b"not here", "text/plain; charset=utf-8")
            return
        try:
            answer = run_once(sample_audio())
        except (ConfigError, SpeechError, VoiceError) as error:
            self._send(200, json.dumps({"error": str(error)}).encode("utf-8"), "application/json")
            return
        self._send(200, json.dumps(answer).encode("utf-8"), "application/json")

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("Kal on http://%s:%d" % (HOST, PORT))
    server.serve_forever()


if __name__ == "__main__":
    main()
