"""The ONVIF proxy checks the camera account itself before it relays a call (output_auth).

Clients authenticate as with a real ONVIF camera: a WS-Security UsernameToken in the SOAP Header
(PasswordDigest or PasswordText), or HTTP Digest or Basic. The PRE_AUTH calls of the ONVIF Core
Specification stay open. A call without valid credentials never reaches the camera.
"""

import base64
import hashlib

import pytest

import onvif_proxy
from fake_tapo import HOST, FakeTapo
from test_proxy import COPY_IP, COPY_MAC, DEVICE, HA, MEDIA_NS, PROTECT, PTZ_NS, call, signed

USER, PASSWORD = "cams", "secret"


@pytest.fixture
def tapo():
    with FakeTapo() as fake:
        yield fake


@pytest.fixture
def guarded(tapo):
    app = onvif_proxy.create_app(
        camera=tapo.url,
        camera_host=HOST,
        camera_port=2020,
        copy_ip=COPY_IP,
        copy_mac=COPY_MAC,
        hostname="cams-c210",
        streams={"/stream1": "c210", "/stream2": "c210_sub"},
        account=(USER, PASSWORD),
    )
    return app.test_client()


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


def test_a_camera_that_challenges_over_http_hands_its_challenge_to_the_client(guarded, tapo):
    tapo.challenge = True
    response = call(guarded, unsigned("GetProfiles", MEDIA_NS))
    assert_not_authorized(response)
    assert response.headers["WWW-Authenticate"] == 'Digest realm="tapo", nonce="abc", qop="auth"'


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


def digest(uri: str, password: str = PASSWORD, realm: str = "tapo", nonce: str = "abc", method: str = "POST") -> str:
    ha1 = hashlib.md5(f"{USER}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
    response = hashlib.md5(f"{ha1}:{nonce}:00000001:xyz:auth:{ha2}".encode()).hexdigest()
    return (
        f'Digest username="{USER}", realm="{realm}", nonce="{nonce}", uri="{uri}", qop=auth, nc=00000001,'
        f' cnonce="xyz", response="{response}", algorithm=MD5'
    )


def test_a_valid_http_digest_is_relayed_with_its_header(guarded, tapo):
    auth = digest("/onvif/service")
    response = call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=auth)
    assert response.status_code != 401
    assert reached(tapo, "GetProfiles")
    assert tapo.requests[-1]["headers"]["Authorization"] == auth


def test_a_wrong_http_digest_is_refused(guarded, tapo):
    assert_not_authorized(
        call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=digest("/onvif/service", "wrong"))
    )
    assert all(b"GetProfiles" not in b for b in relayed_ops(tapo))


def test_an_http_digest_for_another_path_is_refused(guarded, tapo):
    response = call(guarded, unsigned("GetProfiles", MEDIA_NS), Authorization=digest("/onvif/device_service"))
    assert_not_authorized(response)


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
    for key in ("ONVIF_USER", "ONVIF_PASSWORD", "ONVIF_PASSWORD_FILE", "OUTPUT_AUTH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {**ENV, **values}.items():
        monkeypatch.setenv(key, value)


def test_the_account_comes_from_a_secret_file(monkeypatch, tmp_path):
    secret = tmp_path / "CAM_SOURCE_PASSWORD"
    secret.write_text("  s3cret\n", encoding="utf-8")
    env(monkeypatch, ONVIF_USER="cams", ONVIF_PASSWORD_FILE=str(secret))
    assert onvif_proxy.config_from_env()["account"] == ("cams", "s3cret")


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
