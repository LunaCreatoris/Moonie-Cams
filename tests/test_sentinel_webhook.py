"""The sentinel's webhook support (sentinel/webhook.py): posts each state change of its camera."""

import http.server
import json
import threading
import urllib.error

import pytest

import webhook

TOKEN = "t0k3n-s3cr3t"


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
    result, logs = settings(tmp_path, CAMS_WEBHOOK_ON_START="true")
    assert result == ("http://n8n:5678/webhook/abc", TOKEN, True)
    assert logs == ["posting state changes to http://n8n:5678 with a bearer token"]
    assert not any(TOKEN in line or "/webhook/abc" in line for line in logs)


def test_settings_without_a_token_file(tmp_path):
    result, logs = settings(tmp_path)
    assert result == ("http://n8n:5678/webhook/abc", None, False)
    assert logs == ["posting state changes to http://n8n:5678"]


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


# The notifier: what the sentinel calls with each change


def notifier(on_start=False, deliver=None):
    sent = []

    def record(url, data, host, token):
        sent.append((url, data, host, token))
        return True

    note = webhook.Notifier(
        "http://n8n:5678/webhook/abc",
        TOKEN,
        on_start,
        "cam",
        "192.0.2.2:554",
        "moonie-cams",
        deliver=deliver or record,
        now=lambda: "2026-11-23T10:00:00Z",
    )
    return note, sent


def test_the_first_state_is_only_remembered():
    note, sent = notifier()
    note(True)
    note(False)
    assert wait_for(lambda: sent)
    assert [data["state"] for _, data, _, _ in sent] == ["offline"]
    url, data, host, token = sent[0]
    assert (url, host, token) == ("http://n8n:5678/webhook/abc", "moonie-cams", TOKEN)
    assert data == state()


def test_on_start_posts_the_first_state_too():
    note, sent = notifier(on_start=True)
    note(True)
    assert wait_for(lambda: sent)
    assert sent[0][1]["state"] == "online"


def test_the_notifier_never_waits_for_the_endpoint():
    # The sentinel's loop calls it: a stuck endpoint must not hold the call
    release = threading.Event()
    note, _ = notifier(on_start=True, deliver=lambda *args: release.wait(5))
    started = threading.Event()
    threading.Thread(target=lambda: (note(True), note(False), started.set()), daemon=True).start()
    assert started.wait(1)
    release.set()


def test_no_url_gives_no_notifier(tmp_path):
    for env in ({}, {"CAMS_WEBHOOK_URL": ""}, {"CAMS_WEBHOOK_URL": "  "}):
        assert webhook.notifier(env, "cam", "192.0.2.2:554", log=lambda line: pytest.fail(line)) is None


def test_a_bad_url_gives_no_notifier_and_says_so(tmp_path):
    logs = []
    assert webhook.notifier({"CAMS_WEBHOOK_URL": "ftp://x/y"}, "cam", "192.0.2.2:554", log=logs.append) is None
    assert logs == ["webhook off: CAMS_WEBHOOK_URL must be an http:// or https:// URL"]


def test_a_sentinel_posts_its_changes_to_a_real_endpoint(receiver, tmp_path):
    # End to end: the sentinel's loop on scripted probes, the real notifier, a real HTTP endpoint
    import sentinel

    (tmp_path / "token").write_text(TOKEN + "\n", encoding="utf-8")
    env = {"CAMS_WEBHOOK_URL": receiver, "WEBHOOK_HOST": "moonie-cams", "TOKEN_FILE": str(tmp_path / "token")}
    note = webhook.notifier(env, "cam", "192.0.2.2:554", log=lambda line: None)
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    probes = [up, down, down, down, up, up]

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
            apply=lambda online, addrs: None,
            # Changes come seconds apart in real life; a newer pending state would replace an unsent one
            sleep=lambda seconds: threading.Event().wait(0.2),
            log=lambda line: None,
            record=note,
        )
    assert wait_for(lambda: len(Receiver.seen) >= 2)
    assert [body["state"] for _, _, body in Receiver.seen] == ["offline", "online"]
    path, headers, body = Receiver.seen[0]
    assert path == "/webhook/abc" and headers["Authorization"] == f"Bearer {TOKEN}"
    assert set(body) == {"camera", "state", "since", "source", "host"}
    assert (body["camera"], body["source"], body["host"]) == ("cam", "192.0.2.2:554", "moonie-cams")


def test_an_endpoint_that_is_down_never_stops_the_sentinel(tmp_path):
    import sentinel

    # Nothing listens on this port: every post fails, the loop goes on and applies every change
    env = {"CAMS_WEBHOOK_URL": "http://127.0.0.1:9/hook", "TOKEN_FILE": str(tmp_path / "none")}
    note = webhook.notifier(env, "cam", "192.0.2.2:554", log=lambda line: None)
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    probes, applied = [up, down, down, down, up, up], []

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
            apply=lambda online, addrs: applied.append(online),
            sleep=lambda seconds: None,
            log=lambda line: None,
            record=note,
        )
    assert applied == [True, False, True]
