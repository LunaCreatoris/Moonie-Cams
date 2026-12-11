"""The sentinel's webhook support (sentinel/webhook.py): posts each state change of its camera."""

import http.server
import itertools
import json
import os
import socket
import sys
import threading
import time
import urllib.error

import pytest

import webhook

TOKEN = "t0k3n-s3cr3t"

# These tests fork while pytest runs threads (the receiver fixtures); the sentinel itself forks before starting any
pytestmark = pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")


def state(camera="cam", value="offline", since="2026-11-23T10:00:00Z"):
    return {"camera": camera, "state": value, "since": since, "source": "192.0.2.2:554"}


# Payload, token and retries


def test_payload_is_the_whitelisted_state_plus_the_host():
    assert json.loads(webhook.payload({**state(), "extra": 1}, "moonie-cams")) == {**state(), "host": "moonie-cams"}


def test_payload_refuses_nan():
    with pytest.raises(ValueError):
        webhook.payload(state(since=float("nan")), "moonie-cams")


class Receiver(http.server.BaseHTTPRequestHandler):
    seen: list = []
    status = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Receiver.seen.append((self.path, dict(self.headers), json.loads(body)))
        self.send_response(Receiver.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def receiver():
    Receiver.seen, Receiver.status = [], 200
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/webhook/abc"
    server.shutdown()
    server.server_close()


def test_post_sends_json_with_the_bearer_token(receiver):
    assert webhook.post(receiver, webhook.payload(state(), "moonie-cams"), TOKEN) == 200
    path, headers, body = Receiver.seen[0]
    assert path == "/webhook/abc"
    assert headers["Content-Type"] == "application/json"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert body == {**state(), "host": "moonie-cams"}


def test_post_without_a_token_sends_no_authorization(receiver):
    webhook.post(receiver, webhook.payload(state(), "moonie-cams"), None)
    assert "Authorization" not in Receiver.seen[0][1]


def test_post_raises_on_an_error_status(receiver):
    Receiver.status = 500
    with pytest.raises(urllib.error.HTTPError):
        webhook.post(receiver, b"{}", None)


def test_post_never_follows_a_redirect(receiver):
    # A redirect would carry the token to another address
    Receiver.status = 302
    with pytest.raises(urllib.error.HTTPError):
        webhook.post(receiver, b"{}", TOKEN)
    assert len(Receiver.seen) == 1


@pytest.fixture
def dripping():
    """An endpoint that takes the request, then sends its answer one byte at a time, never finishing: each
    socket operation is quick, only a total deadline stops it."""
    server = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def serve():
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            with conn:
                conn.recv(65536)
                for byte in itertools.cycle(b"HTTP/1.1 200 OK\r\nX-Slow: "):
                    if stop.is_set():
                        break
                    try:
                        conn.sendall(bytes([byte]))
                    except OSError:
                        break
                    stop.wait(0.1)

    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}/webhook/abc"
    stop.set()
    server.close()


def test_post_has_a_total_deadline(dripping, monkeypatch):
    monkeypatch.setattr(webhook, "DEADLINE", 1)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        webhook.post(dripping, b"{}", TOKEN)
    # Per socket operation (TIMEOUT, 5 s) the endpoint never stalls: only the total deadline ends the post
    assert time.monotonic() - started < webhook.TIMEOUT


def test_post_ignores_the_environment_proxies(receiver, monkeypatch):
    # A proxy from the environment would see the URL's path (the webhook's secret) and the token
    proxied = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            proxied.append(self.path)
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    try:
        for key in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(key, raising=False)
        for key in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
            monkeypatch.setenv(key, f"http://127.0.0.1:{proxy.server_address[1]}")
        assert webhook.post(receiver, webhook.payload(state(), "moonie-cams"), TOKEN) == 200
    finally:
        proxy.shutdown()
        proxy.server_close()
    assert proxied == [] and len(Receiver.seen) == 1


def test_deliver_retries_with_backoff_then_gives_up():
    calls, sleeps, logs = [], [], []

    def post(url, body, token):
        calls.append(body)
        raise urllib.error.URLError(OSError(f"refused {TOKEN} {url}"))

    assert (
        webhook.deliver(
            "http://n8n:5678/webhook/x", state(), "h", TOKEN, post=post, sleep=sleeps.append, log=logs.append
        )
        is False
    )
    assert len(calls) == 1 + len(webhook.BACKOFF)
    assert sleeps == list(webhook.BACKOFF)
    assert sleeps == sorted(sleeps) and len(sleeps) >= 2
    assert logs[-1] == "gave up on cam offline"
    # Neither the token nor the URL (its path is the webhook's secret) reaches the logs
    assert not any(TOKEN in line or "webhook/x" in line for line in logs)


def test_deliver_stops_at_the_first_success():
    calls, logs = [], []

    def post(url, body, token):
        calls.append(body)
        if len(calls) == 1:
            raise urllib.error.HTTPError(url, 503, "busy", {}, None)
        return 200

    assert webhook.deliver("http://x/", state(), "h", TOKEN, post=post, sleep=lambda s: None, log=logs.append)
    assert len(calls) == 2
    assert logs == ["send cam offline failed (attempt 1/4): HTTP 503", "sent cam offline (HTTP 200)"]


@pytest.mark.parametrize("code", [400, 401, 403, 404, 410, 422])
def test_deliver_fails_fast_on_a_client_error(code):
    calls, sleeps, logs = [], [], []

    def post(url, body, token):
        calls.append(body)
        raise urllib.error.HTTPError(url, code, "no", {}, None)

    assert webhook.deliver("http://x/", state(), "h", TOKEN, post=post, sleep=sleeps.append, log=logs.append) is False
    assert len(calls) == 1 and sleeps == []
    assert logs == [f"dropped cam offline: HTTP {code}, not retried"]


@pytest.mark.parametrize("code", [408, 429, 500, 503])
def test_deliver_retries_a_timeout_a_throttle_and_a_server_error(code):
    calls = []

    def post(url, body, token):
        calls.append(body)
        raise urllib.error.HTTPError(url, code, "busy", {}, None)

    quiet = {"sleep": lambda s: None, "log": lambda s: None}
    assert webhook.deliver("http://x/", state(), "h", TOKEN, post=post, **quiet) is False
    assert len(calls) == 1 + len(webhook.BACKOFF)


def wait_for(check, limit=5.0):
    event = threading.Event()
    for _ in range(int(limit / 0.02)):
        if check():
            return True
        event.wait(0.02)
    return check()


def test_one_camera_never_waits_for_another():
    # Each camera has its own mailbox and worker: a webhook stuck on one camera's retries holds no other one
    release, sent = threading.Event(), []

    def send(data):
        if data["camera"] == "slow":
            release.wait(5)
        sent.append(data["camera"])

    boxes = webhook.Mailboxes(send)
    boxes.put(state("slow"))
    boxes.put(state("fast"))
    assert wait_for(lambda: sent)
    assert sent == ["fast"]
    release.set()


def test_flaps_while_the_endpoint_is_down_give_only_the_latest_state():
    # The first post is stuck (endpoint down); meanwhile the camera flaps four times
    release, started, sent = threading.Event(), threading.Event(), []

    def send(data):
        started.set()
        release.wait(5)
        sent.append(data["state"])
        return True

    boxes = webhook.Mailboxes(send)
    boxes.put(state(value="offline"))
    assert started.wait(5)
    for value in ("online", "offline", "online", "offline", "online"):
        boxes.put(state(value=value))
    release.set()
    assert wait_for(lambda: len(sent) >= 2)
    wait_for(lambda: False, 0.3)
    assert sent == ["offline", "online"]


def test_a_pending_state_equal_to_the_one_just_sent_is_dropped():
    release, started, sent = threading.Event(), threading.Event(), []

    def send(data):
        started.set()
        release.wait(5)
        sent.append(data["state"])
        return True

    boxes = webhook.Mailboxes(send)
    boxes.put(state(value="offline"))
    assert started.wait(5)
    # Back online, then down again before the endpoint answered: the endpoint ends where it was told
    boxes.put(state(value="online"))
    boxes.put(state(value="offline"))
    release.set()
    assert wait_for(lambda: sent)
    wait_for(lambda: False, 0.3)
    assert sent == ["offline"]


def test_the_newest_pending_state_replaces_the_older_one():
    release, started, sent = threading.Event(), threading.Event(), []

    def send(data):
        started.set()
        release.wait(5)
        sent.append(data["since"])
        return True

    boxes = webhook.Mailboxes(send)
    boxes.put(state(value="offline", since="t1"))
    assert started.wait(5)
    boxes.put(state(value="online", since="t2"))
    boxes.put(state(value="online", since="t3"))
    release.set()
    assert wait_for(lambda: len(sent) >= 2)
    assert sent == ["t1", "t3"]


def test_a_camera_keeps_its_order():
    sent, done = [], threading.Event()

    def send(data):
        sent.append(data["state"])
        if len(sent) == 3:
            done.set()
        return True

    boxes = webhook.Mailboxes(send)
    for count, value in enumerate(("offline", "online", "offline"), start=1):
        boxes.put(state(value=value))
        assert wait_for(lambda count=count: len(sent) >= count)
    assert done.wait(5)
    assert sent == ["offline", "online", "offline"]


# Settings


def settings(tmp_path, **env):
    logs = []
    env.setdefault("CAMS_WEBHOOK_URL", "http://n8n:5678/webhook/abc")
    result = webhook.settings(env, tmp_path / "CAMS_WEBHOOK_TOKEN", log=logs.append)
    return result, logs


def test_an_empty_url_turns_the_webhook_off(tmp_path):
    result, logs = settings(tmp_path, CAMS_WEBHOOK_URL="  ")
    assert result is None
    assert logs == ["webhook off: CAMS_WEBHOOK_URL is empty"]


@pytest.mark.parametrize("url", ["n8n:5678/webhook", "ftp://n8n/x", "file:///etc/passwd", "http://"])
def test_a_url_that_is_not_http_turns_the_webhook_off(tmp_path, url):
    result, logs = settings(tmp_path, CAMS_WEBHOOK_URL=url)
    assert result is None
    assert logs == ["webhook off: CAMS_WEBHOOK_URL must be an http:// or https:// URL"]


def test_settings_read_the_token_and_never_log_it(tmp_path):
    (tmp_path / "CAMS_WEBHOOK_TOKEN").write_text(TOKEN + "\n", encoding="utf-8")
    result, logs = settings(tmp_path, CAMS_WEBHOOK_URL="https://n8n:5678/webhook/abc", CAMS_WEBHOOK_ON_START="true")
    assert result == ("https://n8n:5678/webhook/abc", TOKEN, True)
    assert logs == ["posting state changes to https://n8n:5678 with a bearer token"]
    assert not any(TOKEN in line or "/webhook/abc" in line for line in logs)


CLEAR = "webhook: http:// sends each change in clear over the camera network"


def test_settings_without_a_token_file(tmp_path):
    result, logs = settings(tmp_path)
    assert result == ("http://n8n:5678/webhook/abc", None, False)
    # Allowed without a token, with a warning: the URL's path and the changes cross the camera network in clear
    assert logs == [CLEAR, "posting state changes to http://n8n:5678"]


def test_https_without_a_token_gives_no_warning(tmp_path):
    result, logs = settings(tmp_path, CAMS_WEBHOOK_URL="https://n8n/webhook/abc")
    assert result == ("https://n8n/webhook/abc", None, False)
    assert logs == ["posting state changes to https://n8n"]


@pytest.mark.parametrize("insecure", [None, "", "false", "1", "yes"])
def test_a_token_over_http_turns_the_webhook_off(tmp_path, insecure):
    (tmp_path / "CAMS_WEBHOOK_TOKEN").write_text(TOKEN, encoding="utf-8")
    env = {} if insecure is None else {"CAMS_WEBHOOK_INSECURE": insecure}
    result, logs = settings(tmp_path, **env)
    assert result is None
    assert logs == [
        "webhook off: CAMS_WEBHOOK_URL is http:// and a token is set, which would cross the camera network in"
        " clear; use https:// or set CAMS_WEBHOOK_INSECURE=true"
    ]


@pytest.mark.parametrize("insecure", ["true", "TRUE", " true "])
def test_a_token_over_http_needs_the_explicit_opt_in(tmp_path, insecure):
    (tmp_path / "CAMS_WEBHOOK_TOKEN").write_text(TOKEN, encoding="utf-8")
    result, logs = settings(tmp_path, CAMS_WEBHOOK_INSECURE=insecure)
    assert result == ("http://n8n:5678/webhook/abc", TOKEN, False)
    assert logs == [CLEAR, "posting state changes to http://n8n:5678 with a bearer token"]


@pytest.mark.parametrize(
    "url", ["http://[::1", "http://[::1/webhook/abc", "http://n8n:99999/webhook/abc", "https://[zz]/webhook/abc"]
)
def test_an_invalid_url_turns_the_webhook_off(tmp_path, url):
    result, logs = settings(tmp_path, CAMS_WEBHOOK_URL=url)
    assert result is None
    assert logs == ["webhook off: CAMS_WEBHOOK_URL is not a valid URL"]


@pytest.mark.parametrize("value", ["", "\n", "a\nb", "a b", "café"])
def test_a_bad_token_turns_the_webhook_off(tmp_path, value):
    (tmp_path / "CAMS_WEBHOOK_TOKEN").write_text(value, encoding="utf-8")
    result, logs = settings(tmp_path)
    assert result is None
    assert logs == ["webhook off: secrets/CAMS_WEBHOOK_TOKEN must hold one line of printable ASCII, no spaces"]


def test_an_unreadable_token_turns_the_webhook_off(tmp_path):
    (tmp_path / "CAMS_WEBHOOK_TOKEN").mkdir()
    result, logs = settings(tmp_path)
    assert result is None
    assert logs == ["webhook off: cannot read secrets/CAMS_WEBHOOK_TOKEN"]


@pytest.mark.parametrize(
    ("value", "expected"), [("true", True), ("TRUE", True), ("false", False), ("", False), ("1", False)]
)
def test_on_start_is_off_unless_true(tmp_path, value, expected):
    result, _ = settings(tmp_path, CAMS_WEBHOOK_ON_START=value)
    assert result[2] is expected


# The sender: a child process, forked by the sentinel, that drops to nobody with no capability and posts.
# The sentinel (the parent) only writes fixed-size messages to a pipe; it never touches the network.


def test_a_message_is_small_fixed_and_round_trips():
    for online in (True, False):
        message = webhook.encode(online, "2026-11-23T10:00:00Z")
        assert len(message) == webhook.MESSAGE_SIZE
        assert webhook.decode(message) == ("online" if online else "offline", "2026-11-23T10:00:00Z")


@pytest.mark.parametrize(
    "message",
    [b"2" + b"2026-11-23T10:00:00Z\n", b"1" + b"2026-11-23T10:00:00Z\r", b"1" + b"2026-11-23 10:00:00Z\n", b"1" * 22],
)
def test_a_malformed_message_is_refused(message):
    assert webhook.decode(message) is None


def test_encode_refuses_a_bad_time():
    with pytest.raises(ValueError):
        webhook.encode(True, "yesterday")


def test_messages_are_read_whole_from_the_pipe_and_bad_ones_dropped():
    read, write = os.pipe()
    logs = []
    good = webhook.encode(False, "2026-11-23T10:00:00Z")
    # Split across writes, with one malformed record in the middle
    os.write(write, good[:5])
    os.write(write, good[5:] + b"x" * webhook.MESSAGE_SIZE + webhook.encode(True, "2026-11-23T10:00:05Z"))
    os.close(write)
    try:
        got = list(webhook.read_messages(read, log=logs.append))
    finally:
        os.close(read)
    assert got == [("offline", "2026-11-23T10:00:00Z"), ("online", "2026-11-23T10:00:05Z")]
    assert logs == ["webhook: dropped a malformed message"]


def test_the_child_sends_nothing_when_it_cannot_drop_its_privileges():
    read, write = os.pipe()
    os.write(write, webhook.encode(False, "2026-11-23T10:00:00Z"))
    os.close(write)
    sent, logs = [], []

    def drop():
        raise PermissionError(1, "Operation not permitted")

    try:
        code = webhook.run_child(
            read, "http://x/", TOKEN, "cam", "192.0.2.2:554", "h", drop=drop, deliver=sent.append, log=logs.append
        )
    finally:
        os.close(read)
    assert code == webhook.DROP_FAILED and sent == []
    assert logs == ["webhook off: the sender cannot drop its privileges (PermissionError)"]


def test_the_child_posts_each_message_once_it_dropped_its_privileges():
    read, write = os.pipe()
    os.write(write, webhook.encode(False, "2026-11-23T10:00:00Z"))
    os.close(write)
    order, sent = [], []

    def deliver(url, data, host, token):
        sent.append((url, data, host, token))
        return True

    try:
        code = webhook.run_child(
            read,
            "http://x/",
            TOKEN,
            "cam",
            "192.0.2.2:554",
            "h",
            drop=lambda: order.append("drop"),
            deliver=deliver,
            log=lambda line: None,
        )
    finally:
        os.close(read)
    assert code == 0 and order == ["drop"]
    assert wait_for(lambda: sent)
    assert sent == [("http://x/", state(), "h", TOKEN)]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def recording_child(path):
    """A child that writes each message it reads to a file, in place of posting it."""

    def child(fd):
        for value, since in webhook.read_messages(fd, log=lambda line: None):
            with open(path, "a", encoding="utf-8") as file:
                file.write(f"{value} {since}\n")
        return 0

    return child


def sender(child, on_start=False, clock=None, logs=None):
    return webhook.Sender(
        "http://n8n:5678/webhook/abc",
        TOKEN,
        on_start,
        "cam",
        "192.0.2.2:554",
        "moonie-cams",
        child=child,
        now=lambda: "2026-11-23T10:00:00Z",
        clock=clock or Clock(),
        log=(logs if logs is not None else []).append,
    )


def lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_the_first_state_is_only_remembered(tmp_path):
    note = sender(recording_child(tmp_path / "got"))
    note.start()
    try:
        note(True)
        note(False)
    finally:
        assert wait_for(lambda: lines(tmp_path / "got"))
        note.stop()
    assert lines(tmp_path / "got") == ["offline 2026-11-23T10:00:00Z"]


def test_on_start_posts_the_first_state_too(tmp_path):
    note = sender(recording_child(tmp_path / "got"), on_start=True)
    note.start()
    try:
        note(True)
        assert wait_for(lambda: lines(tmp_path / "got"))
    finally:
        note.stop()
    assert lines(tmp_path / "got") == ["online 2026-11-23T10:00:00Z"]


def test_the_sender_never_waits_for_its_child(tmp_path):
    # A child that reads nothing: the pipe fills, the sentinel's call still returns at once
    note = sender(lambda fd: threading.Event().wait(30) and 0, on_start=True)
    note.start()
    try:
        started = time.monotonic()
        for index in range(20000):
            note(index % 2 == 0)
        assert time.monotonic() - started < 5
    finally:
        note.stop()


def test_a_dead_child_is_restarted_with_a_backoff_and_gets_the_state_it_missed(tmp_path):
    clock, logs = Clock(), []
    runs = tmp_path / "runs"

    def child(fd):
        with open(runs, "a", encoding="utf-8") as file:
            file.write("run\n")
        if len(lines(runs)) == 1:
            return 1
        return recording_child(tmp_path / "got")(fd)

    note = sender(child, on_start=True, clock=clock, logs=logs)
    note.start()
    try:
        assert wait_for(lambda: (note.check(), note.pid is None)[1])
        assert logs == ["webhook: the sender stopped (exit 1); restarting it in 1 s"]
        # A change while it is down is kept, then handed to the next child
        note(False)
        note.check()
        assert note.pid is None and lines(runs) == ["run"]
        clock.now += webhook.RESTART[0]
        note.check()
        assert note.pid is not None
        assert wait_for(lambda: lines(tmp_path / "got"))
    finally:
        note.stop()
    assert lines(tmp_path / "got") == ["offline 2026-11-23T10:00:00Z"]


def test_the_restart_backoff_grows_and_resets_after_a_stable_run():
    clock, logs = Clock(), []
    note = sender(lambda fd: 1, clock=clock, logs=logs)
    delays = []
    try:
        for _ in range(len(webhook.RESTART) + 1):
            note.start()
            assert wait_for(lambda: (note.check(), note.pid is None)[1])
            delays.append(note.next_start - clock.now)
        assert delays == [*webhook.RESTART, webhook.RESTART[-1]]
        # A child that ran for STABLE seconds starts the backoff over
        note.start()
        clock.now += webhook.STABLE
        assert wait_for(lambda: (note.check(), note.pid is None)[1])
        assert note.next_start - clock.now == webhook.RESTART[0]
    finally:
        note.stop()


def test_a_child_that_cannot_drop_its_privileges_turns_the_webhook_off_for_good():
    clock, logs = Clock(), []
    note = sender(lambda fd: webhook.DROP_FAILED, clock=clock, logs=logs)
    note.start()
    try:
        assert wait_for(lambda: (note.check(), note.off)[1])
        assert logs == ["webhook off: the sender could not drop its privileges; not restarted"]
        clock.now += 10_000
        note.check()
        note(False)
        assert note.pid is None
    finally:
        note.stop()


def test_stop_ends_the_child(tmp_path):
    note = sender(lambda fd: threading.Event().wait(30) and 0)
    note.start()
    pid = note.pid
    note.stop()
    assert note.pid is None
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


def test_no_url_gives_no_notifier(tmp_path):
    for env in ({}, {"CAMS_WEBHOOK_URL": ""}, {"CAMS_WEBHOOK_URL": "  "}):
        assert webhook.notifier(env, "cam", "192.0.2.2:554", log=lambda line: pytest.fail(line)) is None


def test_a_bad_url_gives_no_notifier_and_says_so(tmp_path):
    logs = []
    assert webhook.notifier({"CAMS_WEBHOOK_URL": "ftp://x/y"}, "cam", "192.0.2.2:554", log=logs.append) is None
    assert logs == ["webhook off: CAMS_WEBHOOK_URL must be an http:// or https:// URL"]


def test_an_invalid_url_gives_no_notifier(tmp_path):
    logs = []
    assert webhook.notifier({"CAMS_WEBHOOK_URL": "http://[::1"}, "cam", "192.0.2.2:554", log=logs.append) is None
    assert logs == ["webhook off: CAMS_WEBHOOK_URL is not a valid URL"]


def run_sentinel(note, probes, applied=None, pause=0.2):
    import sentinel

    probes = list(probes)

    class Stop(BaseException):
        pass

    def probe(host, port):
        if not probes:
            raise Stop
        return probes.pop(0)

    with pytest.raises(Stop):
        sentinel.loop(
            "192.0.2.2",
            554,
            554,
            probe=probe,
            reachable=lambda port: True,
            apply=lambda online, addrs: (applied if applied is not None else []).append(online),
            # Changes come seconds apart in real life; a newer pending state would replace an unsent one
            sleep=lambda seconds: threading.Event().wait(pause),
            log=lambda line: None,
            record=note,
            tick=note.check,
        )


def test_a_sentinel_posts_its_changes_to_a_real_endpoint(receiver, tmp_path, monkeypatch):
    # End to end: the sentinel's loop on scripted probes, the real sender process, a real HTTP endpoint.
    # Dropping to nobody needs root; the drop itself has its own test below.
    monkeypatch.setattr(webhook, "drop_privileges", lambda: None)
    (tmp_path / "token").write_text(TOKEN + "\n", encoding="utf-8")
    env = {
        "CAMS_WEBHOOK_URL": receiver,
        "CAMS_WEBHOOK_INSECURE": "true",
        "WEBHOOK_HOST": "moonie-cams",
        "TOKEN_FILE": str(tmp_path / "token"),
    }
    note = webhook.notifier(env, "cam", "192.0.2.2:554", log=lambda line: None)
    note.start()
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    try:
        run_sentinel(note, [up, down, down, down, up, up])
        # The receiver lives in this process: its records come back from the child's posts
        assert wait_for(lambda: len(Receiver.seen) >= 2)
    finally:
        note.stop()
    assert [body["state"] for _, _, body in Receiver.seen] == ["offline", "online"]
    path, headers, body = Receiver.seen[0]
    assert path == "/webhook/abc" and headers["Authorization"] == f"Bearer {TOKEN}"
    assert set(body) == {"camera", "state", "since", "source", "host"}
    assert (body["camera"], body["source"], body["host"]) == ("cam", "192.0.2.2:554", "moonie-cams")


def test_an_endpoint_that_is_down_never_stops_the_sentinel(tmp_path, monkeypatch):
    monkeypatch.setattr(webhook, "drop_privileges", lambda: None)
    # Nothing listens on this port: every post fails, the loop goes on and applies every change
    env = {"CAMS_WEBHOOK_URL": "http://127.0.0.1:9/hook", "TOKEN_FILE": str(tmp_path / "none")}
    note = webhook.notifier(env, "cam", "192.0.2.2:554", log=lambda line: None)
    note.start()
    applied = []
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    try:
        run_sentinel(note, [up, down, down, down, up, up], applied, pause=0)
    finally:
        note.stop()
    assert applied == [True, False, True]


def test_a_sender_that_dies_never_stops_the_sentinel():
    applied = []
    note = sender(lambda fd: 1, on_start=True)
    note.start()
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    try:
        run_sentinel(note, [up, down, down, down, up, up], applied, pause=0.05)
    finally:
        note.stop()
    assert applied == [True, False, True]


# Dropping the sender's privileges: only provable on Linux, as root with CAP_SETUID and CAP_SETGID (the test
# container of `just test`); `just roles-check` proves it again in the image, with the sentinel's capabilities.

LINUX_ROOT = sys.platform.startswith("linux") and os.geteuid() == 0


def in_child(work):
    """Run work() in a forked child; what it returns (a str), or the exception's name."""
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        try:
            out = work()
        except BaseException as error:
            out = f"raised {type(error).__name__}"
        os.write(write, out.encode())
        os._exit(0)
    os.close(write)
    chunks = []
    while chunk := os.read(read, 65536):
        chunks.append(chunk)
    os.close(read)
    os.waitpid(pid, 0)
    return b"".join(chunks).decode()


@pytest.mark.skipif(not LINUX_ROOT, reason="needs Linux and root, as in the image (just test runs there)")
def test_the_sender_drops_to_nobody_with_no_capability(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text(TOKEN, encoding="utf-8")
    secret.chmod(0o600)

    def work():
        webhook.drop_privileges()
        status = webhook.privileges()
        try:
            secret.read_text(encoding="utf-8")
            readable = "yes"
        except PermissionError:
            readable = "no"
        return json.dumps({**status, "readable": readable})

    got = json.loads(in_child(work))
    assert got["Uid"] == ["65534"] * 4 and got["Gid"] == ["65534"] * 4
    assert got["Groups"] == []
    for key in ("CapInh", "CapPrm", "CapEff", "CapAmb"):
        assert int(got[key], 16) == 0, key
    assert got["NoNewPrivs"] == "1"
    assert got["readable"] == "no"


@pytest.mark.skipif(not LINUX_ROOT, reason="needs Linux and root, as in the image (just test runs there)")
def test_dropping_fails_loudly_without_the_right_to_change_user():
    def work():
        os.setgid(12345)
        os.setuid(12345)
        webhook.drop_privileges()
        return "dropped"

    assert in_child(work) == "raised PermissionError"
