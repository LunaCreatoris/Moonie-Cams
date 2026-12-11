# Copyright (C) 2026 LunaCreatoris
# SPDX-License-Identifier: AGPL-3.0-or-later
"""State sentinel: a camera copy goes dark while its source camera is down.

Runs in the copy's network namespace (compose network_mode: service:cam-<name>) with NET_ADMIN only.
Every INTERVAL seconds it opens a TCP connection to the source's host:port and closes it at once:
no session is ever opened, since a Tapo allows one connection per stream. No ping: a camera whose
streaming service hangs still answers ICMP.

DOWN_AFTER failed probes in a row close the copy: an nft table drops every inbound packet but
loopback, the source's own address, the reply direction of flows the copy itself opened (the DNS
answers Docker's resolver forwards from this namespace, the probe, the proxy to the camera, an
RTMP publish) and IPv6 neighbour discovery, which conntrack does not track. A client's flow, new
or established before the copy closed, is original direction from the client's side and stays
dropped. Drop, never reject, so the copy looks unplugged. UP_AFTER successes in a row remove the
table. At start, the first probe sets the state at once.

Docker joins the copy's namespace only when this container starts. If go2rtc restarts, it gets a
new namespace with no rules; this process notices that go2rtc is gone from 127.0.0.1:WATCH_PORT and
exits, and the restart policy starts it again in the new namespace, where it probes afresh.

SIGTERM removes the table before exiting. A hard kill leaves the table in the copy's namespace: the
copy stays closed until the sentinel starts again (it re-probes and applies) or go2rtc restarts.

With CAMS_WEBHOOK_URL set, each state change is also posted to that endpoint (webhook.py, next to
this file) by a child process forked at start, which drops to nobody with no capability before it
touches the network: this process only writes to a pipe, so a slow, failing or dead sender never
delays the probes or nft, and a webhook that cannot start leaves the sentinel running without it.

Environment: MIRROR_HOST, MIRROR_PORT (the source, never its account), WATCH_PORT, and optionally
CAMERA and the webhook's (webhook.py).
"""

import os
import signal
import socket
import subprocess
import sys
import time

import webhook

INTERVAL = 5
TIMEOUT = 2
DOWN_AFTER = 3
UP_AFTER = 2
WATCH_FAILURES = 3
TABLE = "moonie_mirror"


class Debounce:
    """Online/offline from probe results; feed returns the new state on a change, else None."""

    def __init__(self):
        self.online = None
        self.run = 0

    def feed(self, ok: bool):
        if self.online is None:
            self.online = ok
            return ok
        if ok == self.online:
            self.run = 0
            return None
        self.run += 1
        if self.run < (UP_AFTER if ok else DOWN_AFTER):
            return None
        self.online, self.run = ok, 0
        return ok


def probe(host: str, port: int) -> tuple[bool, set[str]]:
    """(reachable, the addresses host resolves to). Connect, then close: nothing is sent."""
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except OSError:
        return False, set()
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT):
            return True, addrs
    except OSError:
        return False, addrs


def ruleset(online: bool, addrs: set[str]) -> str:
    """An nft script that replaces the table atomically; online leaves no table at all."""
    script = f"table inet {TABLE}\ndelete table inet {TABLE}\n"
    if online:
        return script
    # A link-local address comes with its zone (fe80::1%eth0), which nft cannot parse
    plain = sorted({a.split("%", 1)[0] for a in addrs})
    allow = "".join(f"    {'ip6' if ':' in a else 'ip'} saddr {a} accept\n" for a in plain)
    return (
        f"{script}table inet {TABLE} {{\n  chain input {{\n"
        "    type filter hook input priority filter; policy drop;\n"
        '    iif "lo" accept\n'
        "    ct direction reply accept\n"
        "    icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-advert } accept\n"
        f"{allow}  }}\n}}\n"
    )


def apply(online: bool, addrs: set[str], run=subprocess.run) -> None:
    if run(["nft", "-f", "-"], input=ruleset(online, addrs), text=True).returncode != 0:
        raise RuntimeError("nft failed")


def reachable(port: int) -> bool:
    """True when go2rtc listens on localhost, that is, when this process shares its namespace."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=TIMEOUT):
            return True
    except OSError:
        return False


def log(line: str) -> None:
    print(line, flush=True)


def source_label(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def loop(
    host,
    port,
    watch,
    probe=probe,
    reachable=reachable,
    apply=apply,
    sleep=time.sleep,
    log=log,
    exit=sys.exit,
    record=lambda online: None,
    tick=lambda: None,
):
    state, applied, missed = Debounce(), set(), 0
    while True:
        ok, addrs = probe(host, port)
        addrs = addrs or applied
        change = state.feed(ok)
        if change is not None or (state.online is False and addrs != applied):
            apply(state.online, addrs)
            applied = addrs
            if change is not None:
                log(f"source {host}:{port} {'reachable: copy open' if change else 'unreachable: copy closed'}")
                try:
                    record(change)
                except Exception as error:
                    # The webhook never stops the probes or the nft rules
                    log(f"webhook: cannot queue the change: {type(error).__name__}")
        try:
            tick()
        except Exception as error:
            log(f"webhook: cannot check the sender: {type(error).__name__}")
        missed = 0 if reachable(watch) else missed + 1
        if missed >= WATCH_FAILURES:
            log(f"go2rtc unreachable on 127.0.0.1:{watch}; exiting to rejoin its network")
            exit(1)
        sleep(INTERVAL)


def main() -> int:
    host, port, watch = os.environ["MIRROR_HOST"], int(os.environ["MIRROR_PORT"]), int(os.environ["WATCH_PORT"])

    def stop(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    # Each change, posted by the sender when the webhook is on; nothing at all otherwise. Whatever goes wrong
    # while starting it leaves the webhook off, never the sentinel down.
    sender = None
    try:
        sender = webhook.notifier(os.environ, os.environ.get("CAMERA", host), source_label(host, port))
        if sender is not None:
            sender.start()
    except Exception as error:
        log(f"webhook off: cannot start it ({type(error).__name__})")
        sender = None
    try:
        if sender is None:
            loop(host, port, watch, record=lambda online: None, tick=lambda: None)
        else:
            loop(host, port, watch, record=sender, tick=sender.check)
    except SystemExit as done:
        return done.code
    finally:
        # Never leave the copy closed behind a stopped sentinel; the sender is stopped only after that
        try:
            apply(True, set())
        finally:
            if sender is not None:
                try:
                    sender.stop()
                except Exception as error:
                    log(f"webhook: cannot stop the sender: {type(error).__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
