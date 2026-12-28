"""Vercel entry point: one function for the whole app.

Every route on this deployment is served by this one function, because the note,
the call and the job queue all live in the process's memory. A function per route
gives each route its own empty copy: the note recorded in /api/run is invisible to
/api/state and to the queue, which is how the first deployment ended up serving a
page it could not follow. Vercel rewrites every path here and keeps the original
path on the request, so Kal's own handler still routes by the path it sees.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kal.web import Handler as KalHandler


class handler(KalHandler):
    pass
