# Copyright (C) 2026 LunaCreatoris
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhook support of the sentinel: posts its camera's state changes to one HTTP endpoint, as JSON.

The sentinel (sentinel.py) calls the notifier with each new state. It runs in the copy's network
namespace, so the endpoint must be reachable from the camera's network; replies come back even
while the copy is closed (nft lets in the reply direction of flows the copy opened). The body holds
only the FIELDS ("camera", "state": "online"|"offline", "since" (UTC ISO), "source":
"<host>:<port>") plus "host", the compose project.

The first state after the sentinel starts is only remembered, never posted, unless
CAMS_WEBHOOK_ON_START is true: only the changes after that are posted.

This code runs in the process that holds NET_ADMIN, so it stays small: one POST of a body of a few
hundred bytes, the answer's status only (its body is never read), a TIMEOUT per attempt, no
redirect followed (it would carry the token elsewhere). The camera has a one-slot mailbox and its
own worker thread, so a slow or failing endpoint never delays the probe loop or the nft rules, and
never piles up states: a newer state replaces the pending one, and a state equal to the one last
sent is dropped. A post is retried after each BACKOFF delay, then logged and dropped; a 4xx answer
other than 408 and 429 is dropped at once. Changes while the endpoint is down are never replayed
beyond that latest state. Neither the token nor the URL's path (an n8n webhook's secret) is ever
logged.

Environment: CAMS_WEBHOOK_URL (empty or unset: off, no request at all), CAMS_WEBHOOK_ON_START and
WEBHOOK_HOST. Optional bearer token in TOKEN_FILE.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TIMEOUT = 5
# Seconds before each retry; four attempts in all
BACKOFF = (2, 5, 10)
# 4xx answers worth retrying: a request timeout and a throttle; any other 4xx is final
RETRY_4XX = {408, 429}
TOKEN_FILE = "/run/secrets/CAMS_WEBHOOK_TOKEN"
FIELDS = ("camera", "state", "since", "source")


def log(line: str) -> None:
    print(line, flush=True)


def payload(data: dict, host: str) -> bytes:
    body = {field: data[field] for field in FIELDS}
    body["host"] = host
    return json.dumps(body, allow_nan=False).encode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def post(url: str, body: bytes, token: str | None) -> int:
    """POST body as JSON; the HTTP status. Raises on a network error or a status of 300 or more."""
    headers = {"Content-Type": "application/json", "User-Agent": "moonie-cams-webhook"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with OPENER.open(request, timeout=TIMEOUT) as answer:
        return answer.status


def describe(error: Exception) -> str:
    """Why a post failed, without the URL or anything the endpoint sent back."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, urllib.error.URLError) and isinstance(error.reason, BaseException):
        return f"URLError({type(error.reason).__name__})"
    return type(error).__name__


def deliver(url, data, host, token, post=post, sleep=time.sleep, log=log) -> bool:
    """Post one state, retrying after each BACKOFF delay; True once the endpoint took it."""
    body, what = payload(data, host), f"{data['camera']} {data['state']}"
    attempts = len(BACKOFF) + 1
    for attempt, delay in enumerate((0, *BACKOFF), start=1):
        if delay:
            sleep(delay)
        try:
            status = post(url, body, token)
        except Exception as error:
            if isinstance(error, urllib.error.HTTPError) and 400 <= error.code < 500 and error.code not in RETRY_4XX:
                log(f"dropped {what}: HTTP {error.code}, not retried")
                return False
            log(f"send {what} failed (attempt {attempt}/{attempts}): {describe(error)}")
            continue
        log(f"sent {what} (HTTP {status})")
        return True
    log(f"gave up on {what}")
    return False


class Mailbox:
    """One camera's single pending state, and the state last sent."""

    def __init__(self):
        self.ready = threading.Condition()
        self.pending: dict | None = None
        self.sent: str | None = None


class Mailboxes:
    """One mailbox and one thread per camera: in order for a camera, independent across cameras,
    and never more than one pending state each."""

    def __init__(self, send):
        self.send, self.boxes, self.lock = send, {}, threading.Lock()

    def put(self, data: dict) -> None:
        with self.lock:
            box = self.boxes.get(data["camera"])
            if box is None:
                box = self.boxes[data["camera"]] = Mailbox()
                threading.Thread(target=self.work, args=(box,), daemon=True).start()
        with box.ready:
            box.pending = data
            box.ready.notify()

    def work(self, box: Mailbox) -> None:
        while True:
            with box.ready:
                while box.pending is None:
                    box.ready.wait()
                data, box.pending = box.pending, None
                if data["state"] == box.sent:
                    continue
            if self.send(data):
                with box.ready:
                    box.sent = data["state"]


def settings(env, token_file, log=log):
    """(url, token or None, on_start), or None when the webhook is off (logged once)."""
    url = env.get("CAMS_WEBHOOK_URL", "").strip()
    if not url:
        log("webhook off: CAMS_WEBHOOK_URL is empty")
        return None
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        log("webhook off: CAMS_WEBHOOK_URL must be an http:// or https:// URL")
        return None
    token = None
    if os.path.lexists(token_file):
        try:
            with open(token_file, encoding="utf-8") as file:
                text = file.read()
        except (OSError, ValueError):
            log("webhook off: cannot read secrets/CAMS_WEBHOOK_TOKEN")
            return None
        token = text.removesuffix("\n").removesuffix("\r")
        if not token or not all("!" <= c <= "~" for c in token):
            log("webhook off: secrets/CAMS_WEBHOOK_TOKEN must hold one line of printable ASCII, no spaces")
            return None
    on_start = env.get("CAMS_WEBHOOK_ON_START", "").strip().lower() == "true"
    where = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"
    log(f"posting state changes to {where}" + (" with a bearer token" if token else ""))
    return url, token, on_start


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Notifier:
    """What the sentinel calls with each new state of its camera (True: online): hands it to the camera's
    mailbox, whose worker posts it. The first state is only remembered unless on_start is set."""

    def __init__(self, url, token, on_start, camera, source, host, deliver=deliver, now=now_utc):
        self.on_start, self.camera, self.source, self.now = on_start, camera, source, now
        self.first = True
        self.boxes = Mailboxes(lambda data: deliver(url, data, host, token))

    def __call__(self, online: bool) -> None:
        first, self.first = self.first, False
        if first and not self.on_start:
            return
        state = "online" if online else "offline"
        self.boxes.put({"camera": self.camera, "state": state, "since": self.now(), "source": self.source})


def notifier(env, camera: str, source: str, log=log) -> Notifier | None:
    """The sentinel's notifier, or None when the webhook is off (no URL, or a bad URL or token, logged)."""
    if not env.get("CAMS_WEBHOOK_URL", "").strip():
        return None
    found = settings(env, env.get("TOKEN_FILE", TOKEN_FILE), log=log)
    if found is None:
        return None
    url, token, on_start = found
    return Notifier(url, token, on_start, camera, source, env.get("WEBHOOK_HOST", ""))
