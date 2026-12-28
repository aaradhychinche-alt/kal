"""Vercel adapter: routes /api/state to Kal's own handler.

One difference from the local server, and it is about where the state lives. On
Vercel every route is its own function with its own memory, so the note a person
just recorded is in the instance that answered /api/run, not in the one that
answers /api/state. The page treats a 404 here as "that note is gone" and clears
itself, which would wipe a perfectly good answer a few seconds after it appeared.
So an unknown session answers 200 with no state instead: the page keeps what it
has, and nothing on it is wrong.
"""

import json
import os
import sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kal.web import SESSIONS, SESSIONS_LOCK, Handler as KalHandler

TARGET = "/api/state"


class handler(KalHandler):
    def do_GET(self):
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        session_id = (parse_qs(query).get("session") or [""])[0]
        with SESSIONS_LOCK:
            known = session_id in SESSIONS
        if not known:
            body = json.dumps({"state": "unknown"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.path = TARGET + ("?" + query if query else "")
        return KalHandler.do_GET(self)
