"""The state sentinel: debounce, probe, nft ruleset, netns watch and a clean stop."""

import signal
import socket
import subprocess

import pytest

import sentinel


def feed(results):
    """Every transition a sequence of probe results gives, as (index, state)."""
    state = sentinel.Debounce()
    return [(i, change) for i, ok in enumerate(results) if (change := state.feed(ok)) is not None]


def test_first_probe_sets_the_state_at_once():
    assert feed([True]) == [(0, True)]
    assert feed([False]) == [(0, False)]


def test_three_failures_in_a_row_go_offline():
    assert feed([True, False, False]) == [(0, True)]
    assert feed([True, False, False, False]) == [(0, True), (3, False)]


def test_two_successes_in_a_row_come_back():
    assert feed([False, True]) == [(0, False)]
    assert feed([False, True, True]) == [(0, False), (2, True)]


def test_a_flapping_source_never_moves_the_state():
    assert feed([True, False, False, True, False, False, True]) == [(0, True)]
    assert feed([False, True, False, True, False]) == [(0, False)]


def test_a_success_resets_the_failure_count():
    assert feed([True, False, False, True, False, False, False]) == [(0, True), (6, False)]


def test_state_holds_after_a_transition():
    assert feed([True, False, False, False, False, True, True, True]) == [(0, True), (3, False), (6, True)]


class FakeSocket:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_probe_connects_and_closes_at_once(monkeypatch):
    calls = []
    monkeypatch.setattr(sentinel.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, "", ("192.0.2.2", 554))])

    def connect(address, timeout):
        calls.append((address, timeout))
        return FakeSocket()

    monkeypatch.setattr(sentinel.socket, "create_connection", connect)
    assert sentinel.probe("192.0.2.2", 554) == (True, {"192.0.2.2"})
    assert calls == [(("192.0.2.2", 554), sentinel.TIMEOUT)]
    assert sentinel.TIMEOUT == 2 and sentinel.INTERVAL == 5


def test_probe_keeps_the_address_of_an_unreachable_source(monkeypatch):
    monkeypatch.setattr(sentinel.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, "", ("192.0.2.2", 554))])

    def refuse(address, timeout):
        raise ConnectionRefusedError

    monkeypatch.setattr(sentinel.socket, "create_connection", refuse)
    assert sentinel.probe("192.0.2.2", 554) == (False, {"192.0.2.2"})


def test_probe_fails_when_the_name_does_not_resolve(monkeypatch):
    def gaierror(*args, **kwargs):
        raise socket.gaierror

    monkeypatch.setattr(sentinel.socket, "getaddrinfo", gaierror)
    assert sentinel.probe("camera", 554) == (False, set())


def test_probe_against_a_real_listener():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert sentinel.probe("127.0.0.1", port) == (True, {"127.0.0.1"})
    assert sentinel.probe("127.0.0.1", port)[0] is False


def test_offline_ruleset_drops_everything_but_loopback_and_the_camera():
    script = sentinel.ruleset(False, {"192.0.2.2", "fd00::2"})
    assert "hook input" in script and "policy drop;" in script
    assert 'iif "lo" accept' in script
    assert "ip saddr 192.0.2.2 accept" in script
    assert "ip6 saddr fd00::2 accept" in script
    # Drop, never reject: an unplugged camera sends nothing back
    assert "reject" not in script
    # No state-based exception: established client connections are dropped too
    assert "ct state" not in script


def test_offline_ruleset_lets_in_replies_to_what_the_copy_opened():
    # DNS answers forwarded from the copy's namespace, the probe, the proxy and RTMP publish:
    # only the reply direction of a flow the copy itself started
    assert "    ct direction reply accept\n" in sentinel.ruleset(False, {"192.0.2.2"})


def test_offline_ruleset_keeps_ipv6_neighbour_discovery():
    # Conntrack does not track NDP: without these the copy loses its IPv6 neighbours
    script = sentinel.ruleset(False, {"192.0.2.2"})
    assert "icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-advert } accept" in script
    assert "echo-request" not in script


def test_offline_ruleset_drops_a_scope_id():
    # getaddrinfo gives a link-local address with its zone, which nft cannot parse
    script = sentinel.ruleset(False, {"fe80::1%eth0", "192.0.2.2"})
    assert "ip6 saddr fe80::1 accept" in script
    assert "%" not in script


def test_rulesets_replace_the_table_atomically():
    offline = sentinel.ruleset(False, {"192.0.2.2"})
    online = sentinel.ruleset(True, {"192.0.2.2"})
    head = f"table inet {sentinel.TABLE}\ndelete table inet {sentinel.TABLE}\n"
    # Declaring the table first makes the delete safe when it is not there
    assert offline.startswith(head) and online == head
    assert "192.0.2.2" not in online


def test_apply_feeds_nft_from_stdin():
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs["input"]))
        return subprocess.CompletedProcess(cmd, 0)

    sentinel.apply(False, {"192.0.2.2"}, run=run)
    assert calls == [(["nft", "-f", "-"], sentinel.ruleset(False, {"192.0.2.2"}))]


def test_apply_raises_when_nft_fails():
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1)

    with pytest.raises(RuntimeError, match="nft failed"):
        sentinel.apply(True, set(), run=run)


class Stop(Exception):
    pass


def run_loop(probes, reachable=lambda port: True, after=None):
    """Run the loop on scripted probes; return what it applied and logged."""
    applied, logs, probes = [], [], list(probes)

    def probe(host, port):
        if not probes:
            raise Stop
        return probes.pop(0)

    def exit_(code):
        logs.append(f"exit {code}")
        raise Stop

    with pytest.raises(Stop):
        sentinel.loop(
            "192.0.2.2",
            554,
            1984,
            probe=probe,
            reachable=reachable,
            apply=lambda online, addrs: applied.append((online, set(addrs))),
            sleep=lambda seconds: None,
            log=logs.append,
            exit=exit_,
        )
    return applied, logs


def test_loop_applies_the_first_state_then_only_transitions():
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    applied, logs = run_loop([up, up, down, down, down, down, up, up])
    assert applied == [(True, {"192.0.2.2"}), (False, {"192.0.2.2"}), (True, {"192.0.2.2"})]
    assert len(logs) == 3


def test_loop_logs_carry_host_and_port_only():
    applied, logs = run_loop([(False, {"192.0.2.2"})])
    assert logs == ["source 192.0.2.2:554 unreachable: copy closed"]


def test_loop_follows_a_new_address_while_offline():
    applied, _ = run_loop([(False, {"192.0.2.2"}), (False, set()), (False, {"192.0.2.9"})])
    # A failed lookup keeps the last address; a new one is let through at once
    assert applied == [(False, {"192.0.2.2"}), (False, {"192.0.2.9"})]


def test_loop_exits_once_go2rtc_left_the_namespace():
    seen = iter([True, False, False, False])
    applied, logs = run_loop([(True, {"192.0.2.2"})] * 10, reachable=lambda port: next(seen))
    assert logs[-2:] == ["go2rtc unreachable on 127.0.0.1:1984; exiting to rejoin its network", "exit 1"]


def test_stop_opens_the_copy(monkeypatch):
    calls = []
    monkeypatch.setattr(sentinel, "apply", lambda online, addrs: calls.append(online))
    handlers = {}
    monkeypatch.setattr(sentinel.signal, "signal", lambda sig, handler: handlers.setdefault(sig, handler))

    def loop(*args, **kwargs):
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(sentinel, "loop", loop)
    monkeypatch.setenv("MIRROR_HOST", "192.0.2.2")
    monkeypatch.setenv("MIRROR_PORT", "554")
    monkeypatch.setenv("WATCH_PORT", "554")
    assert sentinel.main() == 0
    assert calls == [True]


# Webhook: with CAMS_WEBHOOK_URL set, the sentinel posts each change itself (sentinel/webhook.py).


@pytest.mark.parametrize(
    ("host", "port", "source"),
    [("192.0.2.2", 554, "192.0.2.2:554"), ("camera.lan", 80, "camera.lan:80"), ("fd00::2", 554, "[fd00::2]:554")],
)
def test_source_label(host, port, source):
    assert sentinel.source_label(host, port) == source


def run_records(probes, record):
    with pytest.raises(Stop):
        probes = list(probes)

        def probe(host, port):
            if not probes:
                raise Stop
            return probes.pop(0)

        applied = []
        sentinel.loop(
            "192.0.2.2",
            554,
            554,
            probe=probe,
            reachable=lambda port: True,
            apply=lambda online, addrs: applied.append(online),
            sleep=lambda seconds: None,
            log=lambda line: None,
            record=record,
        )
    return applied


def test_loop_records_the_first_state_and_each_transition():
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})
    recorded = []
    run_records([up, down, down, down, up, up], recorded.append)
    assert recorded == [True, False, True]


def test_a_failing_record_never_stops_the_probes_or_nft():
    up, down = (True, {"192.0.2.2"}), (False, {"192.0.2.2"})

    def record(online):
        raise RuntimeError("boom")

    applied = run_records([up, down, down, down, up, up], record)
    assert applied == [True, False, True]


def test_loop_ticks_each_round_and_a_failing_tick_never_stops_it():
    up = (True, {"192.0.2.2"})
    ticks, probes, applied = [], [up, up, up], []

    def tick():
        ticks.append(1)
        raise RuntimeError("boom")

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
            tick=tick,
        )
    assert len(ticks) == 3 and applied == [True]


def main_with(monkeypatch, env, record_calls, events=None):
    events = events if events is not None else []
    monkeypatch.setattr(sentinel, "apply", lambda online, addrs: events.append(("apply", online)))
    monkeypatch.setattr(sentinel.signal, "signal", lambda *a: None)
    seen = {}

    def loop(host, port, watch, record, tick):
        seen["record"], seen["tick"] = record, tick
        for online in record_calls:
            record(online)
        raise SystemExit(0)

    monkeypatch.setattr(sentinel, "loop", loop)
    for key in (
        "CAMS_WEBHOOK_URL",
        "CAMS_WEBHOOK_ON_START",
        "CAMS_WEBHOOK_INSECURE",
        "WEBHOOK_HOST",
        "CAMERA",
        "TOKEN_FILE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MIRROR_HOST", "192.0.2.2")
    monkeypatch.setenv("MIRROR_PORT", "554")
    monkeypatch.setenv("WATCH_PORT", "554")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert sentinel.main() == 0
    return seen["record"], seen["tick"]


def test_without_a_url_the_sentinel_builds_no_sender(monkeypatch):
    built = []
    monkeypatch.setattr(sentinel.webhook.Sender, "__init__", lambda *a, **k: built.append(a))
    record, _ = main_with(monkeypatch, {}, [True, False])
    assert built == [] and not isinstance(record, sentinel.webhook.Sender)


HOOK = {"CAMS_WEBHOOK_URL": "http://192.0.2.50:8080/hook", "CAMERA": "c100", "WEBHOOK_HOST": "moonie-cams"}


def test_with_a_url_the_sentinel_starts_its_sender_and_stops_it_after_opening_the_copy(monkeypatch, tmp_path):
    events = []
    monkeypatch.setattr(sentinel.webhook.Sender, "start", lambda self: events.append("start"))
    monkeypatch.setattr(sentinel.webhook.Sender, "stop", lambda self: events.append("stop"))
    record, tick = main_with(monkeypatch, {**HOOK, "TOKEN_FILE": str(tmp_path / "none")}, [], events)
    assert isinstance(record, sentinel.webhook.Sender)
    assert (record.camera, record.source) == ("c100", "192.0.2.2:554")
    assert tick == record.check
    # The copy is opened first: nothing the sender does can keep it closed
    assert events == ["start", ("apply", True), "stop"]


@pytest.mark.parametrize("broken", ["notifier", "start"])
def test_a_webhook_that_cannot_start_leaves_the_sentinel_running_without_it(monkeypatch, tmp_path, capsys, broken):
    def boom(*args, **kwargs):
        raise OSError(24, "Too many open files")

    if broken == "notifier":
        monkeypatch.setattr(sentinel.webhook, "notifier", boom)
    else:
        monkeypatch.setattr(sentinel.webhook.Sender, "start", boom)
    record, tick = main_with(monkeypatch, {**HOOK, "TOKEN_FILE": str(tmp_path / "none")}, [True, False])
    assert not isinstance(record, sentinel.webhook.Sender)
    tick()
    assert "webhook off: cannot start it (OSError)" in capsys.readouterr().out


def test_an_invalid_url_leaves_the_sentinel_running_without_a_webhook(monkeypatch, tmp_path, capsys):
    record, _ = main_with(
        monkeypatch, {"CAMS_WEBHOOK_URL": "http://[::1", "TOKEN_FILE": str(tmp_path / "none")}, [True]
    )
    assert not isinstance(record, sentinel.webhook.Sender)
    assert "webhook off: CAMS_WEBHOOK_URL is not a valid URL" in capsys.readouterr().out
