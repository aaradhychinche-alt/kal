"""A photo of a handwritten list becomes call goals, through Sarvam Vision.

Not every chore arrives as a voice note. Some arrive as a scrap of paper: three
things to sort out, written in pen, photographed on the way out of the door. Sarvam
Vision reads that page and returns the fields it is asked for, so the same schema
that describes a call goal describes a list of them.

The API is a job, not a call: submit returns a job id, the status is polled until it
settles, and the fields come back from the results endpoint. That shape is why the
sleep and the transport are both injected: the tests run the whole poll loop without
a key, without a page and without waiting.
"""

import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import List

from .config import sarvam_api_key

SARVAM_VISION_JOB_URL = "https://api.sarvam.ai/doc-ai/v1/job"
SARVAM_VISION_MODEL = "sarvam-vision-v1"
KEY_HEADER = "api-subscription-key"
TERMINAL_STATUSES = ("completed", "partially_completed", "failed", "rejected")

# The fields Kal needs from each line of the page: what to do, to what, why, and
# when. Sarvam reads the document against this, so the page does not have to be
# typed, translated or reformatted first.
TASK_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "description": "One entry per separate chore written on the page",
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "description": "What has to happen, as a verb: cancel, refund, reschedule, complain",
                        },
                        "subject": {
                            "type": "string",
                            "description": "The thing the action is about, such as broadband or electricity bill",
                        },
                        "reason": {"type": "string", "description": "Why, if the page says why"},
                        "when": {
                            "type": "string",
                            "description": "Any month, date or deadline written next to it",
                        },
                    },
                    "required": ["action", "subject"],
                },
            }
        },
        "required": ["tasks"],
    }
)


class VisionError(RuntimeError):
    """The page could not be read, with a message worth showing a person."""


@dataclass
class DocumentTask:
    """One chore read off the page."""

    action: str = ""
    subject: str = ""
    reason: str = ""
    when: str = ""
    raw: dict = field(default_factory=dict)

    def as_goal_line(self):
        """The same shape the voice path produces, so both feed one pipeline."""
        line = "Action: " + (self.action or "unclear")
        if self.subject:
            line += " | About: " + self.subject
        if self.reason:
            line += " | Because: " + self.reason
        if self.when:
            line += " | When: " + self.when
        return line


@dataclass
class Reading:
    """What the page turned out to say."""

    tasks: List[DocumentTask]
    job_id: str = ""
    status: str = ""
    pages: int = 0
    raw: dict = field(default_factory=dict)


def _multipart(fields, file_field, file_path):
    boundary = "----kal" + uuid.uuid4().hex
    lines = []
    for name, value in fields.items():
        lines.append("--" + boundary)
        lines.append('Content-Disposition: form-data; name="%s"' % name)
        lines.append("")
        lines.append(str(value))
    filename = os.path.basename(file_path)
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    with open(file_path, "rb") as handle:
        payload = handle.read()
    lines.append("--" + boundary)
    lines.append('Content-Disposition: form-data; name="%s"; filename="%s"' % (file_field, filename))
    lines.append("Content-Type: " + content_type)
    lines.append("")
    head = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    tail = ("\r\n--" + boundary + "--\r\n").encode("utf-8")
    return head + payload + tail, "multipart/form-data; boundary=" + boundary


def _urllib_transport(url, headers, body, content_type, timeout):
    method = "POST" if body is not None else "GET"
    request = urllib.request.Request(url, data=body, method=method)
    for name, value in headers.items():
        request.add_header(name, value)
    if content_type:
        request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _parse(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        return error.code, _parse(error.read().decode("utf-8", "replace"))
    except urllib.error.URLError as error:
        raise VisionError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def _error_detail(answer):
    if not isinstance(answer, dict):
        return str(answer)
    error = answer.get("error")
    if isinstance(error, dict):
        return error.get("message") or str(error)
    return answer.get("message") or answer.get("detail") or answer.get("raw") or str(answer)


def submit(
    file_path,
    api_key=None,
    language="indic",
    schema=TASK_SCHEMA,
    mode="basic",
    model=SARVAM_VISION_MODEL,
    transport=None,
    timeout=120,
):
    """Send one photo or PDF and get the job id back."""
    if not file_path:
        raise VisionError("no document given")
    if not os.path.isfile(file_path):
        raise VisionError("document not found: " + str(file_path))

    key = api_key or sarvam_api_key()
    fields = {
        "schema": schema,
        "language": language,
        "model": model,
        "mode": mode,
        "output_format": "json",
    }
    body, content_type = _multipart(fields, "file", file_path)
    send = transport or _urllib_transport

    status, answer = send(
        SARVAM_VISION_JOB_URL + "/extract",
        {KEY_HEADER: key},
        body,
        content_type,
        timeout,
    )
    if status is None or status >= 400:
        raise VisionError("Sarvam Vision refused the document with status %s: %s" % (status, _error_detail(answer)))
    if not isinstance(answer, dict) or not answer.get("job_id"):
        raise VisionError("Sarvam Vision answered without a job id: %r" % (answer,))
    return answer["job_id"], answer


def job_status(job_id, api_key=None, transport=None, timeout=60):
    """Where the job has got to, and how many pages it has read."""
    key = api_key or sarvam_api_key()
    send = transport or _urllib_transport
    status, answer = send(
        "%s/%s/status" % (SARVAM_VISION_JOB_URL, job_id),
        {KEY_HEADER: key},
        None,
        None,
        timeout,
    )
    if status is None or status >= 400:
        raise VisionError("Sarvam Vision status failed with status %s: %s" % (status, _error_detail(answer)))
    if not isinstance(answer, dict):
        raise VisionError("Sarvam Vision returned something unexpected: %r" % (answer,))
    return answer


def job_results(job_id, api_key=None, transport=None, timeout=60):
    """The fields the page was read into."""
    key = api_key or sarvam_api_key()
    send = transport or _urllib_transport
    status, answer = send(
        "%s/%s/results" % (SARVAM_VISION_JOB_URL, job_id),
        {KEY_HEADER: key},
        None,
        None,
        timeout,
    )
    if status is None or status >= 400:
        raise VisionError("Sarvam Vision results failed with status %s: %s" % (status, _error_detail(answer)))
    if not isinstance(answer, dict):
        raise VisionError("Sarvam Vision returned something unexpected: %r" % (answer,))
    return answer


def read_tasks(
    file_path,
    api_key=None,
    language="indic",
    mode="basic",
    poll_seconds=3,
    max_wait=180,
    sleep=time.sleep,
    transport=None,
):
    """Read a page into call tasks, polling the job until it settles.

    A failed or rejected job is an error, not an empty list: an empty list would say
    the page had no chores on it, which is a different and wrong answer.
    """
    job_id, submitted = submit(
        file_path, api_key=api_key, language=language, mode=mode, transport=transport
    )

    waited = 0
    answer = {"status": submitted.get("status", "pending")}
    while answer.get("status") not in TERMINAL_STATUSES:
        if waited >= max_wait:
            raise VisionError(
                "Sarvam Vision was still reading the page after %s seconds (job %s)" % (max_wait, job_id)
            )
        sleep(poll_seconds)
        waited += poll_seconds
        answer = job_status(job_id, api_key=api_key, transport=transport)

    status = answer.get("status")
    if status in ("failed", "rejected"):
        raise VisionError("Sarvam Vision could not read the page: %s (%s)" % (_error_detail(answer), status))

    results = job_results(job_id, api_key=api_key, transport=transport)
    fields = results.get("result") or {}
    rows = fields.get("tasks") or []
    tasks = [
        DocumentTask(
            action=(row.get("action") or "").strip(),
            subject=(row.get("subject") or "").strip(),
            reason=(row.get("reason") or "").strip(),
            when=(row.get("when") or "").strip(),
            raw=row,
        )
        for row in rows
        if isinstance(row, dict)
    ]

    usage = answer.get("usage") or {}
    return Reading(
        tasks=tasks,
        job_id=job_id,
        status=status,
        pages=int(usage.get("pages_processed") or usage.get("pages_total") or 0),
        raw=results,
    )
