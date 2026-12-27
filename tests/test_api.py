"""Tests of the client of the MobileKey cloud."""

import asyncio
from datetime import datetime, timedelta
from functools import partial
from http import HTTPStatus
import json
import logging
from typing import Any
from unittest.mock import Mock

from aiohttp import ClientConnectionError, encode_basic_auth, hdrs
from custom_components.simonsvoss_mobilekey.api import (
    MobileKeyApiClient,
    MobileKeyAuthenticationError,
    MobileKeyConnectionError,
    MobileKeyError,
)
from custom_components.simonsvoss_mobilekey.const import (
    COOKIE_AUTH,
    COOKIE_CLOUDFLARE_BOTMANAGEMENT,
    ENDPOINT_AUTH,
    ENDPOINT_SYSTEM_LOADLOCKING,
    USER_AGENT_DEFAULT,
)
from custom_components.simonsvoss_mobilekey.models import (
    MobileKeyKey4Friends,
    MobileKeyKey4FriendsAuthorization,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMockResponse
from yarl import URL

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .conftest import (
    AUTH,
    KEY_CREATED,
    KEY_GUEST,
    LOCK_FRONT_DOOR,
    LOCKING_SYSTEM,
    PASSWORD,
    USERNAME,
    CloudResponse,
    FakeCloud,
    dto,
)

KEY = MobileKeyKey4Friends(
    id=KEY_GUEST,
    name="Plumber",
    email="plumber@example.com",
    language="fr",
    valid_from=datetime(2026, 6, 21, 8),
    valid_to=datetime(2026, 6, 21, 18),
    state=0,
    authorizations=(
        MobileKeyKey4FriendsAuthorization(
            lock_id=LOCK_FRONT_DOOR, name="Entrance", notes="Second floor"
        ),
    ),
)
EXPIRATION = {"validFrom": "2026-06-21T08:00:00", "validTo": "2026-06-21T18:00:00"}


@pytest.fixture(name="client")
def client_fixture(hass: HomeAssistant) -> MobileKeyApiClient:
    """Return a client which has not contacted the cloud yet."""
    return MobileKeyApiClient(USERNAME, PASSWORD, async_create_clientsession(hass))


@pytest.fixture(name="loaded_client")
async def loaded_client_fixture(client: MobileKeyApiClient) -> MobileKeyApiClient:
    """Return a client which has loaded the locking system."""
    await client.async_get_locking_system()
    return client


async def test_session_opened_once(
    client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test that a single login serves every request."""
    assert not client.authenticated
    await client.async_get_locking_system()
    await client.async_get_locking_system()

    assert client.authenticated
    assert [request.name for request in cloud.requests] == [
        AUTH,
        LOCKING_SYSTEM,
        LOCKING_SYSTEM,
    ]
    login, request, _ = cloud.requests
    assert login.headers[hdrs.AUTHORIZATION] == encode_basic_auth(USERNAME, PASSWORD)
    assert login.headers[hdrs.USER_AGENT] == USER_AGENT_DEFAULT
    # The credentials are only sent to open a session.
    assert hdrs.AUTHORIZATION not in request.headers


@pytest.mark.parametrize(
    ("password", "encoding"),
    [
        pytest.param("motdepasse-été", "latin1", id="latin1"),
        pytest.param("motdepasse-€", "utf-8", id="utf8_only"),
    ],
)
async def test_credentials_encoding(
    hass: HomeAssistant, cloud: FakeCloud, password: str, encoding: str
) -> None:
    """Test that any password can be sent."""
    cloud.authorization = encode_basic_auth(USERNAME, password, encoding)

    await MobileKeyApiClient(
        USERNAME, password, async_create_clientsession(hass)
    ).async_authenticate()

    assert cloud.count(AUTH) == 1


async def test_user_agent(client: MobileKeyApiClient, cloud: FakeCloud) -> None:
    """Test that a changed user agent applies to the next requests."""
    client.user_agent = "MobileKey/9"
    await client.async_get_locking_system()

    assert client.user_agent == "MobileKey/9"
    assert {request.headers[hdrs.USER_AGENT] for request in cloud.requests} == {
        "MobileKey/9"
    }


async def test_expired_cookie_renews_the_session(
    loaded_client: MobileKeyApiClient,
    cloud: FakeCloud,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that the session is renewed before a request the cloud would reject."""
    frozen_time.tick(timedelta(minutes=31))
    await loaded_client.async_get_locking_system()

    assert [request.name for request in cloud.requests[2:]] == [AUTH, LOCKING_SYSTEM]


async def test_revoked_session_is_renewed_once(
    loaded_client: MobileKeyApiClient,
    cloud: FakeCloud,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that a rejected request is sent again with a new session."""
    frozen_time.tick(timedelta(seconds=10))
    cloud.revoke_session()
    await loaded_client.async_get_locking_system()

    assert [request.name for request in cloud.requests[2:]] == [
        LOCKING_SYSTEM,
        AUTH,
        LOCKING_SYSTEM,
    ]


async def test_concurrent_renewals_share_one_login(
    loaded_client: MobileKeyApiClient,
    cloud: FakeCloud,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that concurrent rejected requests log in once."""
    frozen_time.tick(timedelta(seconds=10))
    cloud.revoke_session()
    await asyncio.gather(
        loaded_client.async_open_lock(LOCK_FRONT_DOOR),
        loaded_client.async_read_audit_trail(LOCK_FRONT_DOOR),
    )

    assert cloud.count(AUTH) == 2


@pytest.mark.parametrize("status", [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN])
@pytest.mark.parametrize("endpoint", [AUTH, LOCKING_SYSTEM])
async def test_authentication_rejected(
    client: MobileKeyApiClient, cloud: FakeCloud, endpoint: str, status: HTTPStatus
) -> None:
    """Test rejected credentials, and a request rejected by a new session."""
    cloud.overrides[endpoint] = status

    with pytest.raises(MobileKeyAuthenticationError):
        await client.async_get_locking_system()
    assert client.last_call_successful is False


async def test_login_without_session_cookie(
    client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test a login which opens no session."""
    del cloud.cookies[COOKIE_AUTH]

    with pytest.raises(MobileKeyAuthenticationError, match="No session cookie"):
        await client.async_get_locking_system()


async def test_login_without_cloudflare_cookie(
    client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test that missing Cloudflare cookies do not prevent requests.

    The login is repeated at most once per grace period.
    """
    del cloud.cookies[COOKIE_CLOUDFLARE_BOTMANAGEMENT]
    await client.async_get_locking_system()
    await client.async_get_locking_system()

    assert cloud.count(AUTH) == 1
    assert cloud.count(LOCKING_SYSTEM) == 2


@pytest.mark.parametrize("endpoint", [AUTH, LOCKING_SYSTEM])
@pytest.mark.parametrize(
    ("response", "message"),
    [
        pytest.param(TimeoutError(), "Timeout", id="timeout"),
        pytest.param(
            ClientConnectionError("no route"), "Communication error", id="network"
        ),
        pytest.param(HTTPStatus.BAD_GATEWAY, "HTTP 502 .* <empty body>", id="status"),
    ],
)
async def test_communication_errors(
    client: MobileKeyApiClient,
    cloud: FakeCloud,
    endpoint: str,
    response: CloudResponse,
    message: str,
) -> None:
    """Test the failures of the transport and of the server."""
    cloud.overrides[endpoint] = response

    with pytest.raises(MobileKeyConnectionError, match=message):
        await client.async_get_locking_system()
    assert client.last_call_successful is False


@pytest.mark.parametrize(
    ("response", "excerpt"),
    [
        pytest.param(
            {"text": f" {'x' * 300}"}, f": {'x' * 256}$", id="truncated_to_256"
        ),
        pytest.param({"closing": True}, "<unreadable body: ", id="connection_lost"),
        pytest.param(
            {"response": b"\xff"}, "<unreadable body: UnicodeDecodeError", id="binary"
        ),
    ],
)
async def test_error_body_excerpt(
    client: MobileKeyApiClient,
    cloud: FakeCloud,
    response: dict[str, Any],
    excerpt: str,
) -> None:
    """Test the reason of the server quoted in the errors."""
    cloud.overrides[AUTH] = AiohttpClientMockResponse(
        hdrs.METH_GET,
        URL(ENDPOINT_AUTH),
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        **response,
    )

    with pytest.raises(MobileKeyConnectionError, match=excerpt):
        await client.async_authenticate()


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(b"<html>", id="not_json"),
        pytest.param([], id="not_an_object"),
        pytest.param({"name": "Test house"}, id="incomplete"),
        pytest.param(
            AiohttpClientMockResponse(
                hdrs.METH_GET, URL(ENDPOINT_SYSTEM_LOADLOCKING), closing=True
            ),
            id="connection_lost",
        ),
    ],
)
async def test_malformed_locking_system(
    client: MobileKeyApiClient, cloud: FakeCloud, response: CloudResponse
) -> None:
    """Test that an unusable payload is a retryable failure."""
    cloud.overrides[LOCKING_SYSTEM] = response

    with pytest.raises(MobileKeyConnectionError):
        await client.async_get_locking_system()
    assert client.last_call_successful is False


async def test_command_requires_the_locking_system(
    client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test that no command is sent before the state it has to refer to."""
    with pytest.raises(MobileKeyError, match="must be loaded"):
        await client.async_open_lock(LOCK_FRONT_DOOR)

    assert not cloud.requests
    # Nothing was sent, so nothing is known about the cloud.
    assert client.last_call_successful is None


async def test_command_format(
    loaded_client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test the envelope of the commands.

    The cloud only accepts the type as first property, and expects the version
    string it reported.
    """
    await loaded_client.async_open_lock(LOCK_FRONT_DOOR)

    assert list(json.loads(cloud.requests[-1].body).items()) == [
        ("$type", dto("OpenLockRequest")),
        ("version", cloud.locking_system["version"]),
        ("lockID", LOCK_FRONT_DOOR),
    ]


@pytest.mark.parametrize(
    ("version_info", "expected"),
    [
        pytest.param(
            {"version": "2026-06-21T09:00:00"}, "2026-06-21T09:00:00", id="newer"
        ),
        pytest.param({"version": "2026-06-20T09:00:00"}, None, id="older"),
        pytest.param({"version": "yesterday"}, None, id="malformed"),
        pytest.param({"version": 1}, None, id="not_a_string"),
        pytest.param(None, None, id="missing"),
    ],
)
async def test_version_tracking(
    loaded_client: MobileKeyApiClient,
    cloud: FakeCloud,
    version_info: dict[str, Any] | None,
    expected: str | None,
) -> None:
    """Test that only a more recent version replaces the known one."""
    expected = expected or cloud.locking_system["version"]
    cloud.overrides["OpenLock"] = {
        "$type": dto("OkResponse"),
        "versionInfo": version_info,
    }
    await loaded_client.async_open_lock(LOCK_FRONT_DOOR)

    assert loaded_client.version == datetime.fromisoformat(expected)
    await loaded_client.async_read_audit_trail(LOCK_FRONT_DOOR)
    assert json.loads(cloud.requests[-1].body)["version"] == expected


@pytest.mark.parametrize(
    "response",
    [
        pytest.param({"$type": dto("LockBusyError")}, id="error_dto"),
        pytest.param({"$type": "Other.Response"}, id="other_namespace"),
        pytest.param({}, id="untyped"),
        pytest.param([], id="not_an_object"),
    ],
)
async def test_command_refused_with_http_200(
    loaded_client: MobileKeyApiClient, cloud: FakeCloud, response: CloudResponse
) -> None:
    """Test that a failure reported by the payload only is detected."""
    cloud.overrides["OpenLock"] = response

    with pytest.raises(MobileKeyConnectionError, match="Unexpected response"):
        await loaded_client.async_open_lock(LOCK_FRONT_DOOR)
    assert loaded_client.last_call_successful is False


async def test_door_monitoring_reset_requires_an_ok_response(
    loaded_client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test that the reset of an alarm needs an explicit acknowledgment."""
    await loaded_client.async_reset_door_monitoring(LOCK_FRONT_DOOR)
    assert cloud.commands("ResetDMState") == [{"lockID": LOCK_FRONT_DOOR}]

    cloud.overrides["ResetDMState"] = {"$type": dto("OtherResponse")}
    with pytest.raises(MobileKeyConnectionError):
        await loaded_client.async_reset_door_monitoring(LOCK_FRONT_DOOR)


@pytest.mark.parametrize("keys", [{}, {"keys": None}])
async def test_malformed_key_list(
    loaded_client: MobileKeyApiClient, cloud: FakeCloud, keys: dict[str, Any]
) -> None:
    """Test a key list without keys."""
    cloud.overrides["ListKey4Friends"] = {
        "$type": dto("ListKey4FriendsResponse"),
        **keys,
    }

    with pytest.raises(MobileKeyConnectionError, match="Malformed Key4Friends list"):
        await loaded_client.async_list_key4friends()


async def test_create_key(loaded_client: MobileKeyApiClient, cloud: FakeCloud) -> None:
    """Test the creation of a key, whose ID is given by the cloud."""
    created = await loaded_client.async_create_key4friends(KEY)

    assert created.id == KEY_CREATED
    assert cloud.commands("CreateKey4Friends") == [
        {
            "name": "Plumber",
            "email": "plumber@example.com",
            "language": "fr",
            "expirationSettings": EXPIRATION,
            "authorizations": [{"lockID": LOCK_FRONT_DOOR, "name": "Entrance"}],
        }
    ]


async def test_malformed_creation_response(
    loaded_client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test a creation response without the ID of the key."""
    cloud.overrides["CreateKey4Friends"] = {"$type": dto("OkResponse")}

    with pytest.raises(MobileKeyConnectionError, match="creation payload"):
        await loaded_client.async_create_key4friends(KEY)


async def test_update_key(loaded_client: MobileKeyApiClient, cloud: FakeCloud) -> None:
    """Test the edition of a key, which keeps its notes and warns the guest."""
    await loaded_client.async_update_key4friends(KEY)

    assert cloud.commands("UpdateKey4Friends") == [
        {
            "key4FriendsID": KEY_GUEST,
            "name": "Plumber",
            "language": "fr",
            "expirationSettings": EXPIRATION,
            "authorizations": [
                {
                    "lockID": LOCK_FRONT_DOOR,
                    "name": "Entrance",
                    "notes": "Second floor",
                }
            ],
            "silent": False,
        }
    ]


async def test_delete_key(loaded_client: MobileKeyApiClient, cloud: FakeCloud) -> None:
    """Test the deletion of a key, which warns the guest."""
    await loaded_client.async_delete_key4friends(KEY_GUEST)

    assert cloud.commands("DeleteKey4Friends") == [
        {"key4FriendsID": KEY_GUEST, "silent": False}
    ]


async def test_key_without_validity(
    loaded_client: MobileKeyApiClient, cloud: FakeCloud
) -> None:
    """Test that a key is never sent without its validity window."""
    key = MobileKeyKey4Friends(
        id=0,
        name="Plumber",
        email=None,
        language="fr",
        valid_from=KEY.valid_from,
        valid_to=None,
        state=0,
        authorizations=(),
    )

    with pytest.raises(MobileKeyError, match="complete validity window"):
        await loaded_client.async_create_key4friends(key)
    assert cloud.count("CreateKey4Friends") == 0


@pytest.mark.parametrize("name", ["ListKey4Friends", "CreateKey4Friends", "OpenLock"])
async def test_logs_hold_no_personal_data(
    loaded_client: MobileKeyApiClient,
    cloud: FakeCloud,
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    """Test that unusable payloads are logged without the data they carry."""
    caplog.set_level(logging.DEBUG)
    cloud.overrides[name] = {
        "$type": dto("Error" if name == "OpenLock" else "OtherResponse"),
        "email": "guest@example.com",
        "pinCode": "4711",
    }

    with pytest.raises(MobileKeyConnectionError):
        await {
            "ListKey4Friends": loaded_client.async_list_key4friends,
            "CreateKey4Friends": partial(loaded_client.async_create_key4friends, KEY),
            "OpenLock": partial(loaded_client.async_open_lock, LOCK_FRONT_DOOR),
        }[name]()

    assert "$type, email, pinCode" in caplog.text
    for secret in ("guest@example.com", "4711", PASSWORD, "session-1"):
        assert secret not in caplog.text


async def test_health_listener(client: MobileKeyApiClient, cloud: FakeCloud) -> None:
    """Test that the listener is only called when the health changes."""
    client.set_health_listener(listener := Mock())
    await client.async_get_locking_system()
    await client.async_get_locking_system()
    assert listener.call_count == 1

    cloud.overrides["OpenLock"] = HTTPStatus.BAD_GATEWAY
    with pytest.raises(MobileKeyConnectionError):
        await client.async_open_lock(LOCK_FRONT_DOOR)
    assert listener.call_count == 2

    client.set_health_listener(None)
    await client.async_get_locking_system()
    assert client.last_call_successful is True
    assert listener.call_count == 2
