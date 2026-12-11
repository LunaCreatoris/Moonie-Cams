# Copyright (C) 2026 LunaCreatoris
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhook support of the sentinel: posts its camera's state changes to one HTTP endpoint, as JSON.

Two processes. The sentinel (sentinel.py) holds NET_ADMIN and never touches the endpoint: at start it
forks the sender, a child that drops to uid/gid 65534 (nobody) with no capability and no_new_privs
before it reads anything or opens a socket, then posts. The sentinel hands each new state to the
sender as one fixed-size message over a pipe (MESSAGE_SIZE bytes, written without blocking), so a
slow, stuck or dead sender never delays the probes or the nft rules. A sender that dies is restarted
after a growing delay (RESTART) and gets the latest state it missed; one that cannot drop its
privileges sends nothing and the webhook stays off. The token is read by the sentinel and reaches
the sender through the fork's memory only: never in a command line, an environment or a file.

The sender runs in the copy's network namespace too, so the endpoint must be reachable from the
camera's network; replies come back even while the copy is closed (nft lets in the reply direction
of flows the copy opened). The body holds only the FIELDS ("camera", "state": "online"|"offline",
"since" (UTC ISO), "source": "<host>:<port>") plus "host", the compose project.

The first state after the sentinel starts is only remembered, never posted, unless
CAMS_WEBHOOK_ON_START is true: only the changes after that are posted.

The sending code stays small: one POST of a body of a few hundred bytes, the answer's status only
(its body is never read), a TIMEOUT per socket operation and a DEADLINE for the whole request
(name resolution aside, bounded by the resolver), no redirect followed (it would carry the token
elsewhere), no proxy from the environment. The sender has a one-slot mailbox and a worker thread:
a newer state replaces the pending one, and a state equal to the one last sent is dropped. A post is
retried after each BACKOFF delay, then logged and dropped; a 4xx answer other than 408 and 429 is
dropped at once. Changes while the endpoint is down are never replayed beyond that latest state.
Neither the token nor the URL's path (an n8n webhook's secret) is ever logged.

An http:// URL crosses the camera network in clear: anyone on it can read the URL's path and the
changes, and forge them. Without a token it is allowed, with a warning; with a token it is refused
unless CAMS_WEBHOOK_INSECURE is true.

Environment: CAMS_WEBHOOK_URL (empty or unset: off, no request at all), CAMS_WEBHOOK_ON_START,
CAMS_WEBHOOK_INSECURE and WEBHOOK_HOST. Optional bearer token in TOKEN_FILE.
"""

import ctypes
import http.client
import json
import os
import re
import signal
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

# Seconds per socket operation, and for a whole request (connect, TLS, send, answer)
TIMEOUT = 5
DEADLINE = 10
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


class Deadline:
    """One request's total deadline: when it passes, every socket the request opened is shut down, which
    ends a read or a write stuck on an endpoint that answers a byte at a time. Each socket is watched
    through a duplicate of its descriptor, owned here, so a shutdown never reaches a reused one."""

    def __init__(self, seconds: float):
        self.at = time.monotonic() + seconds
        self.expired = False
        self.watched: list[socket.socket] = []
        self.lock = threading.Lock()
        self.timer = threading.Timer(seconds, self.fire)
        self.timer.daemon = True
        self.timer.start()

    def left(self) -> float:
        left = self.at - time.monotonic()
        if left <= 0:
            raise TimeoutError("webhook deadline passed")
        return left

    def connect(self, address, timeout=TIMEOUT, source_address=None, *args, **kwargs):
        """socket.create_connection, bounded by the deadline, with the socket watched."""
        sock = socket.create_connection(address, min(timeout, self.left()), source_address, *args, **kwargs)
        with self.lock:
            if self.expired:
                sock.close()
                raise TimeoutError("webhook deadline passed")
            self.watched.append(socket.socket(fileno=os.dup(sock.fileno())))
        return sock

    def fire(self) -> None:
        with self.lock:
            self.expired = True
            for sock in self.watched:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self) -> None:
        self.timer.cancel()
        with self.lock:
            for sock in self.watched:
                sock.close()
            self.watched.clear()


def connection(cls, deadline: Deadline):
    """An http.client connection class whose sockets the deadline watches."""

    def build(*args, **kwargs):
        conn = cls(*args, **kwargs)
        conn._create_connection = deadline.connect
        return conn

    return build


class DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline: Deadline):
        super().__init__()
        self.deadline = deadline

    def http_open(self, req):
        return self.do_open(connection(http.client.HTTPConnection, self.deadline), req)


class DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, deadline: Deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, req):
        return self.do_open(connection(http.client.HTTPSConnection, self.deadline), req, context=self._context)


def opener(deadline: Deadline) -> urllib.request.OpenerDirector:
    """No redirect followed, no proxy (an empty ProxyHandler: the environment's are ignored), the deadline on
    every socket."""
    return urllib.request.build_opener(
        NoRedirect, urllib.request.ProxyHandler({}), DeadlineHTTPHandler(deadline), DeadlineHTTPSHandler(deadline)
    )


def post(url: str, body: bytes, token: str | None) -> int:
    """POST body as JSON; the HTTP status. Raises on a network error, a status of 300 or more, or
    TimeoutError once DEADLINE has passed."""
    headers = {"Content-Type": "application/json", "User-Agent": "moonie-cams-webhook"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    deadline = Deadline(DEADLINE)
    try:
        with opener(deadline).open(request, timeout=TIMEOUT) as answer:
            return answer.status
    except urllib.error.HTTPError:
        raise
    except Exception as error:
        if deadline.expired:
            raise TimeoutError("webhook deadline passed") from error
        raise
    finally:
        deadline.close()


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


def is_true(env, key: str) -> bool:
    return env.get(key, "").strip().lower() == "true"


def settings(env, token_file, log=log):
    """(url, token or None, on_start), or None when the webhook is off (logged once)."""
    url = env.get("CAMS_WEBHOOK_URL", "").strip()
    if not url:
        log("webhook off: CAMS_WEBHOOK_URL is empty")
        return None
    try:
        parts = urlsplit(url)
        # Both raise on a bad bracketed host or a port out of range
        hostname, _ = parts.hostname, parts.port
    except ValueError:
        log("webhook off: CAMS_WEBHOOK_URL is not a valid URL")
        return None
    if parts.scheme not in ("http", "https") or not hostname:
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
    if parts.scheme == "http":
        if token and not is_true(env, "CAMS_WEBHOOK_INSECURE"):
            log(
                "webhook off: CAMS_WEBHOOK_URL is http:// and a token is set, which would cross the camera network"
                " in clear; use https:// or set CAMS_WEBHOOK_INSECURE=true"
            )
            return None
        log("webhook: http:// sends each change in clear over the camera network")
    on_start = is_true(env, "CAMS_WEBHOOK_ON_START")
    where = f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"
    log(f"posting state changes to {where}" + (" with a bearer token" if token else ""))
    return url, token, on_start


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# The pipe from the sentinel to its sender: one message per state, "1" (online) or "0" (offline), the time
# it was seen (UTC ISO, to the second) and a newline. Far below PIPE_BUF, so each write is atomic.
MESSAGE_SIZE = 22
MESSAGE_RE = re.compile(rb"[01]\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\n")


def encode(online: bool, since: str) -> bytes:
    message = (b"1" if online else b"0") + since.encode("ascii") + b"\n"
    if not MESSAGE_RE.fullmatch(message):
        raise ValueError("not a UTC ISO time to the second")
    return message


def decode(message: bytes) -> tuple[str, str] | None:
    """(state, since), or None for anything but a well-formed message."""
    if not MESSAGE_RE.fullmatch(message):
        return None
    return ("online" if message[:1] == b"1" else "offline"), message[1:-1].decode("ascii")


def read_messages(fd: int, log=log):
    """Each (state, since) read from fd, until its end; a malformed message is logged and dropped. Never
    holds more than one read and one message in memory."""
    pending = b""
    while chunk := os.read(fd, 4096):
        pending += chunk
        while len(pending) >= MESSAGE_SIZE:
            message, pending = pending[:MESSAGE_SIZE], pending[MESSAGE_SIZE:]
            decoded = decode(message)
            if decoded is None:
                log("webhook: dropped a malformed message")
                continue
            yield decoded


# The sender's user and group: nobody, as 2.0's webhook container ran
NOBODY = 65534
# Exit code of a sender that could not drop its privileges: the webhook stays off, it is not restarted
DROP_FAILED = 3
PR_CAPBSET_DROP = 24
PR_SET_NO_NEW_PRIVS = 38
PR_CAP_AMBIENT = 47
PR_CAP_AMBIENT_CLEAR_ALL = 4
LINUX_CAPABILITY_VERSION_3 = 0x20080522


class CapHeader(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class CapData(ctypes.Structure):
    _fields_ = [("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32), ("inheritable", ctypes.c_uint32)]


def privileges() -> dict:
    """The current process's identity and capabilities, from /proc/self/status: Uid, Gid and Groups as
    lists, CapInh, CapPrm, CapEff, CapBnd, CapAmb (hex) and NoNewPrivs as text."""
    found = {}
    with open("/proc/self/status", encoding="ascii") as status:
        for line in status:
            key, _, value = line.partition(":")
            if key in ("Uid", "Gid", "Groups"):
                found[key] = value.split()
            elif key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NoNewPrivs"):
                found[key] = value.strip()
    return found


def drop_privileges(uid: int = NOBODY, gid: int = NOBODY) -> None:
    """Become uid/gid with no supplementary group, no capability in any set (the bounding set too where the
    process may change it) and no_new_privs; checked afterwards. Raises when any of it fails. Linux only."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]

    def prctl(option: int, arg: int) -> None:
        if libc.prctl(option, arg, 0, 0, 0) != 0:
            errno = ctypes.get_errno()
            raise OSError(errno, os.strerror(errno))

    prctl(PR_SET_NO_NEW_PRIVS, 1)
    # Lowering the bounding set needs CAP_SETPCAP, which the sentinel does not hold: best effort. Without it,
    # no_new_privs and a user other than root keep any of it from coming back.
    try:
        with open("/proc/sys/kernel/cap_last_cap", encoding="ascii") as last:
            top = int(last.read())
    except (OSError, ValueError):
        top = 63
    for cap in range(top + 1):
        libc.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0)
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    # Leaving root already empties the permitted, effective and ambient sets; the inheritable one is not
    header, data = CapHeader(LINUX_CAPABILITY_VERSION_3, 0), (CapData * 2)()
    if libc.capset(ctypes.byref(header), data) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL)
    now = privileges()
    if (
        now.get("Uid") != [str(uid)] * 4
        or now.get("Gid") != [str(gid)] * 4
        or now.get("Groups")
        or any(int(now.get(key, "1"), 16) for key in ("CapInh", "CapPrm", "CapEff", "CapAmb"))
        or now.get("NoNewPrivs") != "1"
    ):
        raise PermissionError("privileges still held after dropping them")


def run_child(fd, url, token, camera, source, host, drop=None, deliver=deliver, log=log) -> int:
    """The sender: drop the privileges, then post each state read from fd until the sentinel closes it.
    Its exit code: 0, or DROP_FAILED when it could not drop them (nothing read, nothing sent)."""
    try:
        (drop or drop_privileges)()
    except Exception as error:
        log(f"webhook off: the sender cannot drop its privileges ({type(error).__name__})")
        return DROP_FAILED
    boxes = Mailboxes(lambda data: deliver(url, data, host, token))
    for value, since in read_messages(fd, log=log):
        boxes.put({"camera": camera, "state": value, "since": since, "source": source})
    return 0


# Seconds before restarting a sender that stopped, one more step each time; a sender that ran STABLE seconds
# starts the steps over
RESTART = (1, 5, 30, 60, 300)
STABLE = 60
# How long stop waits for the sender to end before killing it
STOP_WAIT = 1.0


class Sender:
    """What the sentinel calls with each new state of its camera (True: online): passes it to the sender
    process, never waiting. The first state is only remembered unless on_start is set. check, called at
    each round of the sentinel's loop, reaps a sender that stopped and starts a new one when its delay
    has passed. Nothing here touches the network."""

    def __init__(
        self, url, token, on_start, camera, source, host, child=None, now=now_utc, clock=time.monotonic, log=log
    ):
        self.on_start, self.camera, self.source, self.now, self.clock, self.log = (
            on_start,
            camera,
            source,
            now,
            clock,
            log,
        )
        self.child = child or (lambda fd: run_child(fd, url, token, camera, source, host))
        self.first = True
        self.pid: int | None = None
        self.fd: int | None = None
        self.unsent: bytes | None = None
        self.off = False
        self.failures = 0
        self.started = 0.0
        self.next_start = 0.0

    def start(self) -> None:
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            # The sender: never back into the sentinel's code (its loop, its finally that opens the copy)
            code = 1
            try:
                os.close(write)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                code = self.child(read)
            except BaseException:
                code = 1
            finally:
                os._exit(code)
        os.close(read)
        os.set_blocking(write, False)
        self.pid, self.fd, self.started = pid, write, self.clock()
        if self.unsent:
            self.write(self.unsent)

    def write(self, message: bytes) -> None:
        """Hand a message to the sender, never waiting: kept as unsent when it cannot take it now."""
        try:
            os.write(self.fd, message)
            self.unsent = None
        except (BlockingIOError, BrokenPipeError):
            # Full (the sender is stuck) or gone (check restarts it): only the latest state is worth sending
            self.unsent = message

    def __call__(self, online: bool) -> None:
        first, self.first = self.first, False
        if first and not self.on_start:
            return
        message = encode(online, self.now())
        if self.fd is None:
            self.unsent = None if self.off else message
            return
        self.write(message)

    def check(self) -> None:
        if self.off:
            return
        if self.pid is not None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid == 0:
                if self.unsent:
                    self.write(self.unsent)
                return
            code = os.waitstatus_to_exitcode(status)
            os.close(self.fd)
            self.pid = self.fd = None
            if code == DROP_FAILED:
                self.off, self.unsent = True, None
                self.log("webhook off: the sender could not drop its privileges; not restarted")
                return
            if self.clock() - self.started >= STABLE:
                self.failures = 0
            delay = RESTART[min(self.failures, len(RESTART) - 1)]
            self.failures += 1
            self.next_start = self.clock() + delay
            self.log(f"webhook: the sender stopped (exit {code}); restarting it in {delay} s")
            return
        if self.clock() >= self.next_start:
            self.start()

    def stop(self) -> None:
        if self.pid is None:
            return
        pid, self.pid = self.pid, None
        os.close(self.fd)
        self.fd = None
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        waited = time.monotonic() + STOP_WAIT
        while time.monotonic() < waited:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
            time.sleep(0.02)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)


def notifier(env, camera: str, source: str, log=log) -> Sender | None:
    """The sentinel's sender, not started yet, or None when the webhook is off (no URL, or a bad URL or
    token, logged)."""
    if not env.get("CAMS_WEBHOOK_URL", "").strip():
        return None
    found = settings(env, env.get("TOKEN_FILE", TOKEN_FILE), log=log)
    if found is None:
        return None
    url, token, on_start = found
    return Sender(url, token, on_start, camera, source, env.get("WEBHOOK_HOST", ""), log=log)
