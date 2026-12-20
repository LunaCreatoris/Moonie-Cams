"""The ONVIF proxy checks the camera account itself before it relays a call (output_auth).

Clients authenticate as with a real ONVIF camera: a WS-Security UsernameToken in the SOAP Header
(PasswordDigest or PasswordText), or HTTP Digest or Basic. The PRE_AUTH calls of the ONVIF Core
Specification stay open. A call without valid credentials never reaches the camera.
"""

import base64
import datetime
import hashlib
import re

import pytest

import onvif_proxy
from fake_tapo import HOST, FakeTapo
from test_proxy import COPY_IP, COPY_MAC, DEVICE, HA, MEDIA_NS, PROTECT, PTZ_NS, Clock, call, signed

USER, PASSWORD = "cams", "secret"


@pytest.fixture
def tapo():
    with FakeTapo() as fake:
        yield fake


def guarded_app(tapo, **options):
    app = onvif_proxy.create_app(
        camera=tapo.url,
        camera_host=HOST,
        camera_port=2020,
        copy_ip=COPY_IP,
        copy_mac=COPY_MAC,
        hostname="cams-c210",
        streams={"/stream1": "c210", "/stream2": "c210_sub"},
        account=(USER, PASSWORD),
        **options,
    )
    return app.test_client()


@pytest.fixture
def guarded(tapo):
    return guarded_app(tapo)


def relayed_ops(tapo) -> list[bytes]:
    return [r["body"] for r in tapo.requests]


def reached(tapo, op: str) -> bool:
    return any(f":{op} ".encode() in body or f":{op}>".encode() in body for body in relayed_ops(tapo))


def assert_not_authorized(response):
    assert response.status_code == 401
    assert b"NotAuthorized" in response.data
    assert b"env:Sender" in response.data


def unsigned(op: str, ns: str = DEVICE) -> bytes:
    """A request with no WS-Security header at all."""
    return (
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
        f'<d:{op} xmlns:d="{ns}"/></s:Body></s:Envelope>'
    ).encode()


@pytest.mark.parametrize(
    ("op", "ns"),
    [
        ("GetProfiles", MEDIA_NS),
        ("GetStreamUri", MEDIA_NS),
        ("GetSnapshotUri", MEDIA_NS),
        ("GetDeviceInformation", DEVICE),
        ("GetStatus", PTZ_NS),
    ],
)
def test_a_call_without_credentials_never_reaches_the_camera(guarded, tapo, op, ns):
    response = call(guarded, unsigned(op, ns))
    assert_not_authorized(response)
    # Only the fixed probe that fetches the camera's challenge reaches it, never the client's call
    assert all(body == onvif_proxy.CHALLENGE_PROBE for body in relayed_ops(tapo))


def test_the_camera_never_sees_the_clients_own_unauthenticated_call(guarded, tapo):
    call(guarded, unsigned("GetProfiles", MEDIA_NS))
    # Only the fixed probe that fetches the camera's challenge may reach it, never GetProfiles
    assert all(b"GetProfiles" not in body for body in relayed_ops(tapo))


def test_a_camera_that_challenges_over_http_gets_the_proxys_own_challenge(guarded, tapo):
    tapo.challenge = True
    response = call(guarded, unsigned("GetProfiles", MEDIA_NS))
    assert_not_authorized(response)
    header = response.headers["WWW-Authenticate"]
    # The camera's realm, but a nonce the proxy issued and checks itself, never the camera's
    assert header.startswith('Digest realm="tapo", qop="auth", algorithm=MD5, nonce="')
    assert 'nonce="abc"' not in header


def test_the_challenge_probe_goes_to_the_device_service_only(guarded, tapo):
    tapo.challenge = True
    call(guarded, unsigned("GetProfiles", MEDIA_NS), path="/onvif/media_service?x=1")
    assert [r["path"] for r in tapo.requests] == ["/onvif/device_service?"]


def test_a_camera_that_does_not_challenge_gives_no_challenge(guarded, tapo):
    response = call(guarded, unsigned("GetProfiles", MEDIA_NS))
    assert_not_authorized(response)
    assert "WWW-Authenticate" not in response.headers


@pytest.mark.parametrize(
    "op", ["GetSystemDateAndTime", "GetCapabilities", "GetServices", "GetServiceCapabilities", "GetHostname"]
)
def test_pre_auth_calls_stay_open(guarded, tapo, op):
    call(guarded, unsigned(op))
    assert reached(tapo, op)


ENVELOPE_OPEN = '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
WSA = "http://www.w3.org/2005/08/addressing"
WSSE_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"


def envelope(body: str, header: str | None = None) -> bytes:
    head = "" if header is None else f"<s:Header>{header}</s:Header>"
    return f"{ENVELOPE_OPEN}{head}<s:Body>{body}</s:Body></s:Envelope>".encode()


def test_a_read_nested_in_an_open_call_needs_credentials(guarded, tapo):
    body = envelope(
        f'<d:GetCapabilities xmlns:d="{DEVICE}"><m:GetStreamUri xmlns:m="{MEDIA_NS}">'
        "<m:ProfileToken>profile_1</m:ProfileToken></m:GetStreamUri></d:GetCapabilities>"
    )
    assert_not_authorized(call(guarded, body))
    assert all(b"GetStreamUri" not in b for b in relayed_ops(tapo))


@pytest.mark.parametrize(
    "header",
    [
        f'<m:GetSnapshotUri xmlns:m="{MEDIA_NS}"/>',
        f'<d:GetUsers xmlns:d="{DEVICE}"/>',
        # In a WS-Security or WS-Addressing namespace, under a name neither one defines
        f'<wsse:Security xmlns:wsse="{WSSE_NS}"><wsse:GetUsers/></wsse:Security>',
        f'<a:ReferenceParameters xmlns:a="{WSA}"><d:GetUsers xmlns:d="{DEVICE}"/></a:ReferenceParameters>',
        f'<wsse:Security xmlns:wsse="{WSSE_NS}"><m:GetStreamUri xmlns:m="{MEDIA_NS}"/></wsse:Security>',
    ],
)
def test_a_read_in_the_header_of_an_open_call_needs_credentials(guarded, tapo, header):
    body = envelope(f'<d:GetSystemDateAndTime xmlns:d="{DEVICE}"/>', header)
    assert_not_authorized(call(guarded, body))
    assert all(b"GetSystemDateAndTime" not in b for b in relayed_ops(tapo))


def test_a_parameter_holding_an_element_needs_credentials(guarded, tapo):
    body = envelope(f'<d:GetCapabilities xmlns:d="{DEVICE}"><d:Category><d:GetUsers/></d:Category></d:GetCapabilities>')
    assert_not_authorized(call(guarded, body))


@pytest.mark.parametrize(
    ("body", "header"),
    [
        (f'<d:GetCapabilities xmlns:d="{DEVICE}"><d:Category>All</d:Category></d:GetCapabilities>', None),
        (f'<d:GetServices xmlns:d="{DEVICE}"><d:IncludeCapability>true</d:IncludeCapability></d:GetServices>', None),
        (
            f'<d:GetSystemDateAndTime xmlns:d="{DEVICE}"/>',
            f'<a:Action xmlns:a="{WSA}">{DEVICE}/GetSystemDateAndTime</a:Action>'
            f'<a:MessageID xmlns:a="{WSA}">urn:uuid:1</a:MessageID><a:To xmlns:a="{WSA}">http://x/onvif</a:To>'
            f'<a:ReplyTo xmlns:a="{WSA}"><a:Address>http://www.w3.org/2005/08/addressing/anonymous</a:Address>'
            "</a:ReplyTo>",
        ),
        (
            f'<d:GetSystemDateAndTime xmlns:d="{DEVICE}"/>',
            f'<wsse:Security xmlns:wsse="{WSSE_NS}"><wsse:UsernameToken><wsse:Username>x</wsse:Username>'
            "<wsse:Password>y</wsse:Password></wsse:UsernameToken></wsse:Security>",
        ),
    ],
)
def test_an_open_call_with_its_own_parameters_and_headers_stays_open(guarded, tapo, body, header):
    op = re.search(r"<d:(\w+)", body).group(1)
    assert call(guarded, envelope(body, header)).status_code != 401
    assert reached(tapo, op)


def test_a_nested_read_with_the_account_is_relayed(guarded, tapo):
    inner = f'<m:GetProfiles xmlns:m="{MEDIA_NS}"/>'
    body = signed("GetCapabilities", PASSWORD).replace(
        b"</ns0:GetCapabilities>", inner.encode() + b"</ns0:GetCapabilities>"
    )
    assert call(guarded, body).status_code != 401
    assert reached(tapo, "GetCapabilities")


def stamp(when: datetime.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = datetime.datetime(2026, 6, 1, 12, 0, 0, tzinfo=datetime.UTC)


@pytest.mark.parametrize(("minutes", "accepted"), [(0, True), (4.5, True), (-4.5, True), (5.5, False), (-5.5, False)])
def test_a_digest_token_is_accepted_within_five_minutes_of_its_created_time(tapo, minutes, accepted):
    client = guarded_app(tapo, wall=lambda: NOW)
    created = stamp(NOW + datetime.timedelta(minutes=minutes))
    response = call(client, signed("GetDeviceInformation", PASSWORD, created=created))
    assert (response.status_code != 401) is accepted
    assert reached(tapo, "GetDeviceInformation") is accepted


@pytest.mark.parametrize("created", ["", "yesterday", "2026-06-01", "2026-13-01T00:00:00Z"])
def test_a_digest_token_without_a_valid_created_time_is_refused(tapo, created):
    client = guarded_app(tapo, wall=lambda: NOW)
    body = signed("GetDeviceInformation", PASSWORD, created="2026-06-01T12:00:00Z").replace(
        b">2026-06-01T12:00:00Z<", f">{created}<".encode()
    )
    assert_not_authorized(call(client, body))


def test_a_replayed_digest_token_is_refused(guarded, tapo):
    body = signed("GetDeviceInformation", PASSWORD)
    assert call(guarded, body).status_code == 200
    assert_not_authorized(call(guarded, body))
    # The same token moved onto another call is a replay too
    nonce = re.search(rb"<wsse:Nonce>([^<]+)<", body).group(1)
    created = re.search(rb">([0-9T:.Z-]+)</wsu:Created>", body).group(1).decode()
    again = signed("GetProfiles", PASSWORD, MEDIA_NS, created=created, nonce=base64.b64decode(nonce))
    assert_not_authorized(call(guarded, again))
    assert not reached(tapo, "GetProfiles")


def test_the_replay_cache_is_bounded(monkeypatch, tapo):
    monkeypatch.setattr(onvif_proxy, "REPLAY_MAX", 2)
    clock = Clock()
    client = guarded_app(tapo, clock=clock, wall=lambda: NOW)
    created = stamp(NOW)
    for _ in range(2):
        assert call(client, signed("GetDeviceInformation", PASSWORD, created=created)).status_code == 200
    # Full of live tokens: a new one is refused rather than an old one forgotten
    assert_not_authorized(call(client, signed("GetDeviceInformation", PASSWORD, created=created)))
    # Once they are past the window they make room again
    clock.now += 2 * onvif_proxy.TOKEN_WINDOW + 1
    assert call(client, signed("GetDeviceInformation", PASSWORD, created=created)).status_code == 200


CAMERA_TIME = (
    "<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:DateTimeType>NTP</tt:DateTimeType>"
    "<tt:UTCDateTime><tt:Time><tt:Hour>13</tt:Hour><tt:Minute>0</tt:Minute><tt:Second>0</tt:Second></tt:Time>"
    "<tt:Date><tt:Year>2026</tt:Year><tt:Month>6</tt:Month><tt:Day>1</tt:Day></tt:Date></tt:UTCDateTime>"
    "</tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>"
)


def test_a_token_on_the_cameras_clock_is_accepted_once_the_client_asked_it(tapo):
    from fake_tapo import ENVELOPE

    client = guarded_app(tapo, wall=lambda: NOW)
    camera_now = stamp(NOW + datetime.timedelta(hours=1))
    # Before the client reads the camera's clock, a token on it is an hour off the proxy's
    assert_not_authorized(call(client, signed("GetDeviceInformation", PASSWORD, created=camera_now)))
    tapo.answers["GetSystemDateAndTime"] = (200, ENVELOPE.format(CAMERA_TIME), "application/soap+xml")
    call(client, unsigned("GetSystemDateAndTime"))
    # Clients set their Created from the camera's clock, read with GetSystemDateAndTime
    assert call(client, signed("GetDeviceInformation", PASSWORD, created=camera_now)).status_code == 200
    # The proxy's own clock still counts
    assert call(client, signed("GetDeviceInformation", PASSWORD, created=stamp(NOW))).status_code == 200


def test_a_valid_ws_security_digest_is_relayed(guarded, tapo):
    response = call(guarded, signed("GetDeviceInformation", PASSWORD))
    assert response.status_code == 200
    assert b"Tapo C210" in response.data


def test_a_wrong_ws_security_digest_is_refused(guarded, tapo):
    assert_not_authorized(call(guarded, signed("GetDeviceInformation", "wrong")))
    assert tapo.requests == []


def test_a_wrong_user_is_refused(guarded, tapo):
    body = signed("GetDeviceInformation", PASSWORD).replace(b">cams<", b">admin<")
    assert_not_authorized(call(guarded, body))
    assert tapo.requests == []


def test_a_plain_text_password_token_is_accepted(guarded, tapo):
    body = (
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Header>'
        '<wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
        "<wsse:UsernameToken><wsse:Username>cams</wsse:Username>"
        '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0'
        f'#PasswordText">{PASSWORD}</wsse:Password></wsse:UsernameToken></wsse:Security></s:Header>'
        f'<s:Body><d:GetProfiles xmlns:d="{MEDIA_NS}"/></s:Body></s:Envelope>'
    ).encode()
    assert call(guarded, body).status_code != 401
    assert reached(tapo, "GetProfiles")


def test_two_tokens_are_refused(guarded, tapo):
    body = signed("GetDeviceInformation", PASSWORD)
    start, end = (
        body.index(b"<wsse:UsernameToken>"),
        body.index(b"</wsse:UsernameToken>") + len(b"</wsse:UsernameToken>"),
    )
    body = body[:end] + body[start:end] + body[end:]
    assert_not_authorized(call(guarded, body))
    assert tapo.requests == []


def test_a_token_in_the_body_is_not_ws_security(guarded, tapo):
    token = (
        "<wsse:Security xmlns:wsse='http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd'>"
        f"<wsse:UsernameToken><wsse:Username>cams</wsse:Username><wsse:Password>{PASSWORD}</wsse:Password>"
        "</wsse:UsernameToken></wsse:Security>"
    )
    body = unsigned("GetProfiles", MEDIA_NS).replace(b"<s:Body>", b"<s:Body>" + token.encode())
    response = call(guarded, body)
    assert response.status_code in (401, 500)
    assert all(b"GetProfiles" not in b for b in relayed_ops(tapo))


def digest(
    uri: str,
    nonce: str,
    password: str = PASSWORD,
    realm: str = "tapo",
    method: str = "POST",
    nc: str = "00000001",
    cnonce: str = "xyz",
) -> str:
    ha1 = hashlib.md5(f"{USER}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    response = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode()).hexdigest()
    return (
        f'Digest username="{USER}", realm="{realm}", nonce="{nonce}", uri="{uri}", qop=auth, nc={nc},'
        f' cnonce="{cnonce}", response="{response}", algorithm=MD5'
    )


def proxy_nonce(guarded, tapo) -> str:
    """The nonce of the proxy's own challenge, as a client gets it."""
    tapo.challenge = True
    header = call(guarded, unsigned("GetProfiles", MEDIA_NS)).headers["WWW-Authenticate"]
    return re.search(r'nonce="([^"]+)"', header).group(1)


def test_a_valid_http_digest_is_checked_then_the_proxy_signs_in_to_the_camera(guarded, tapo):
    nonce = proxy_nonce(guarded, tapo)
    tapo.http_account = (USER, PASSWORD)
    auth = digest("/onvif/service", nonce)
    response = call(guarded, unsigned("GetDeviceInformation"), Authorization=auth)
    assert response.status_code == 200
    assert reached(tapo, "GetDeviceInformation")
    # The client's digest answers the proxy's nonce: the camera gets the proxy's own, on its nonce
    sent = tapo.requests[-1]["headers"]["Authorization"]
    assert sent != auth
    assert 'nonce="abc"' in sent


def test_a_digest_on_the_cameras_nonce_is_refused(guarded, tapo):
    tapo.challenge = True
    tapo.http_account = (USER, PASSWORD)
    assert_not_authorized(
        call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=digest("/onvif/service", "abc"))
    )
    assert all(b"GetProfiles" not in b for b in relayed_ops(tapo))


def test_a_wrong_http_digest_is_refused(guarded, tapo):
    nonce = proxy_nonce(guarded, tapo)
    auth = digest("/onvif/service", nonce, "wrong")
    assert_not_authorized(call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=auth))
    assert all(b"GetProfiles" not in b for b in relayed_ops(tapo))


def test_an_http_digest_for_another_path_is_refused(guarded, tapo):
    nonce = proxy_nonce(guarded, tapo)
    response = call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=digest("/onvif/device_service", nonce))
    assert_not_authorized(response)


def test_an_http_digest_for_another_realm_is_refused(guarded, tapo):
    nonce = proxy_nonce(guarded, tapo)
    auth = digest("/onvif/service", nonce, realm="other")
    assert_not_authorized(call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=auth))


def test_a_replayed_http_digest_is_refused(guarded, tapo):
    nonce = proxy_nonce(guarded, tapo)
    tapo.http_account = (USER, PASSWORD)
    auth = digest("/onvif/service", nonce)
    assert call(guarded, unsigned("GetDeviceInformation"), Authorization=auth).status_code == 200
    count = len(tapo.requests)
    # The same header again, with any body: refused, and the client is told to take a fresh nonce
    replay = call(guarded, unsigned("ContinuousMove", PTZ_NS), Authorization=auth)
    assert_not_authorized(replay)
    assert "stale=true" in replay.headers["WWW-Authenticate"]
    assert all(b"ContinuousMove" not in r["body"] for r in tapo.requests[count:])
    # The next count on the same nonce is fine
    auth = digest("/onvif/service", nonce, nc="00000002")
    assert call(guarded, unsigned("GetDeviceInformation"), Authorization=auth).status_code == 200


def test_an_expired_proxy_nonce_is_stale(tapo):
    clock = Clock()
    client = guarded_app(tapo, clock=clock)
    nonce = proxy_nonce(client, tapo)
    clock.now += onvif_proxy.DIGEST_NONCE_LIFETIME + 1
    response = call(client, unsigned("GetProfiles", MEDIA_NS), Authorization=digest("/onvif/service", nonce))
    assert_not_authorized(response)
    assert "stale=true" in response.headers["WWW-Authenticate"]


def test_a_nonce_from_another_proxy_is_refused(guarded, tapo):
    other = guarded_app(tapo)
    nonce = proxy_nonce(other, tapo)
    assert_not_authorized(
        call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=digest("/onvif/service", nonce))
    )


def test_http_basic_is_accepted(guarded, tapo):
    basic = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    assert call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=basic).status_code != 401
    assert reached(tapo, "GetProfiles")
    wrong = "Basic " + base64.b64encode(f"{USER}:nope".encode()).decode()
    assert_not_authorized(call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=wrong))


def test_an_empty_body_needs_http_credentials(guarded, tapo):
    response = guarded.post("/onvif/service", data=b"", base_url=f"http://{COPY_IP}:2020")
    assert_not_authorized(response)
    assert all(body == onvif_proxy.CHALLENGE_PROBE for body in relayed_ops(tapo))


def test_ptz_without_credentials_takes_no_hold(guarded, tapo):
    move = unsigned("ContinuousMove", PTZ_NS)
    assert_not_authorized(call(guarded, move, source=PROTECT))
    # Another client, with the account, gets PTZ at once
    call(guarded, signed("ContinuousMove", PASSWORD, PTZ_NS), source=HA)
    assert reached(tapo, "ContinuousMove")


def test_without_an_account_nothing_is_checked(tapo):
    app = onvif_proxy.create_app(
        camera=tapo.url,
        camera_host=HOST,
        camera_port=2020,
        copy_ip=COPY_IP,
        copy_mac=COPY_MAC,
        hostname="cams-c210",
        streams={"/stream1": "c210"},
    )
    call(app.test_client(), unsigned("GetProfiles", MEDIA_NS))
    assert reached(tapo, "GetProfiles")


def test_refusals_are_logged_without_credentials(guarded, tapo, capsys):
    call(guarded, unsigned("GetProfiles", MEDIA_NS))
    call(guarded, signed("GetDeviceInformation", "wrong"))
    out = capsys.readouterr().out
    assert " GetProfiles refused:no-auth - " in out
    assert " GetDeviceInformation refused:auth - " in out
    assert "wrong" not in out and "cams" not in out.replace("cams-c210", "")


ENV = {
    "ONVIF_CAMERA": "http://192.0.2.10:2020",
    "ONVIF_STREAMS": '{"/stream1": "c210"}',
    "COPY_IP": COPY_IP,
    "COPY_MAC": COPY_MAC,
    "COPY_HOSTNAME": "cams-c210",
}


def env(monkeypatch, **values):
    for key in ("ONVIF_USER", "ONVIF_USER_FILE", "ONVIF_PASSWORD", "ONVIF_PASSWORD_FILE", "OUTPUT_AUTH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {**ENV, **values}.items():
        monkeypatch.setenv(key, value)


def test_the_account_comes_from_a_secret_file(monkeypatch, tmp_path):
    secret = tmp_path / "CAM_SOURCE_PASSWORD"
    secret.write_text("  s3cret\n", encoding="utf-8")
    env(monkeypatch, ONVIF_USER="cams", ONVIF_PASSWORD_FILE=str(secret))
    assert onvif_proxy.config_from_env()["account"] == ("cams", "s3cret")


def test_the_user_may_come_from_a_secret_file(monkeypatch, tmp_path):
    user = tmp_path / "CAM_SOURCE_USER"
    user.write_text("tapo\n", encoding="utf-8")
    secret = tmp_path / "CAM_SOURCE_PASSWORD"
    secret.write_text("s3cret", encoding="utf-8")
    env(monkeypatch, ONVIF_USER_FILE=str(user), ONVIF_PASSWORD_FILE=str(secret))
    assert onvif_proxy.config_from_env()["account"] == ("tapo", "s3cret")


@pytest.mark.parametrize("content", [None, "\n"])
def test_an_unreadable_or_empty_user_file_stops_the_proxy(monkeypatch, tmp_path, content):
    user = tmp_path / "CAM_SOURCE_USER"
    if content is not None:
        user.write_text(content, encoding="utf-8")
    env(monkeypatch, ONVIF_USER_FILE=str(user), ONVIF_PASSWORD="x")
    with pytest.raises(ValueError, match="ONVIF_USER_FILE"):
        onvif_proxy.config_from_env()


@pytest.mark.parametrize("key", ["ONVIF_USER_FILE", "ONVIF_PASSWORD_FILE"])
def test_a_secret_file_that_is_not_utf8_stops_the_proxy_without_echoing_it(monkeypatch, tmp_path, key):
    # Audit run 3 (F2): the codec's own message names the offending byte, a piece of the secret.
    bad = tmp_path / "BAD"
    bad.write_bytes(b"pa\xffss")
    good = tmp_path / "GOOD"
    good.write_text("cams", encoding="utf-8")
    other = "ONVIF_PASSWORD_FILE" if key == "ONVIF_USER_FILE" else "ONVIF_USER_FILE"
    env(monkeypatch, **{key: str(bad), other: str(good)})
    with pytest.raises(ValueError) as caught:
        onvif_proxy.config_from_env()
    assert str(caught.value) == f"{key} cannot be read"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_user_and_user_file_together_stop_the_proxy(monkeypatch, tmp_path):
    user = tmp_path / "CAM_SOURCE_USER"
    user.write_text("tapo", encoding="utf-8")
    env(monkeypatch, ONVIF_USER="cams", ONVIF_USER_FILE=str(user), ONVIF_PASSWORD="x")
    with pytest.raises(ValueError, match="not both"):
        onvif_proxy.config_from_env()


def test_the_account_may_be_given_inline(monkeypatch):
    env(monkeypatch, ONVIF_USER="cams", ONVIF_PASSWORD="pa$w0rd")
    assert onvif_proxy.config_from_env()["account"] == ("cams", "pa$w0rd")


def test_no_account_stops_the_proxy_unless_output_auth_is_off(monkeypatch):
    env(monkeypatch)
    with pytest.raises(ValueError, match="ONVIF_USER"):
        onvif_proxy.config_from_env()
    env(monkeypatch, OUTPUT_AUTH="off")
    assert onvif_proxy.config_from_env()["account"] is None


@pytest.mark.parametrize("values", [{"ONVIF_USER": "cams"}, {"ONVIF_USER": "", "ONVIF_PASSWORD": "x"}])
def test_an_incomplete_account_stops_the_proxy(monkeypatch, values):
    env(monkeypatch, **values)
    with pytest.raises(ValueError):
        onvif_proxy.config_from_env()


def test_an_empty_password_file_stops_the_proxy(monkeypatch, tmp_path):
    secret = tmp_path / "EMPTY"
    secret.write_text("\n", encoding="utf-8")
    env(monkeypatch, ONVIF_USER="cams", ONVIF_PASSWORD_FILE=str(secret))
    with pytest.raises(ValueError, match="empty"):
        onvif_proxy.config_from_env()
