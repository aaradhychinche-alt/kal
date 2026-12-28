"""Vercel adapter: routes /api/webhook to Kal's own handler. No Kal code is changed."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kal.web import Handler as KalHandler

TARGET = "/api/webhook"


class handler(KalHandler):
    def do_POST(self):
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        self.path = TARGET + ("?" + query if query else "")
        return KalHandler.do_POST(self)
