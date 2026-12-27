"""Fixtures for the SimonsVoss MobileKey tests."""

from asyncio import AbstractEventLoop, Event
from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
import json as json_module
from typing import Any, Final
from unittest.mock import AsyncMock, patch

from aiohttp import ClientSession, encode_basic_auth, hdrs
from custom_components.simonsvoss_mobilekey import PLATFORMS as _INTEGRATION_PLATFORMS
from custom_components.simonsvoss_mobilekey.const import (
    COOKIE_AUTH,
    COOKIE_CLOUDFLARE_BOTMANAGEMENT,
    COOKIE_CLOUDFLARE_USER_VID,
    DOMAIN,
    ENDPOINT_AUTH,
    ENDPOINT_PERFORMREQUEST,
    ENDPOINT_SYSTEM_LOADLOCKING,
)
from custom_components.simonsvoss_mobilekey.models import _log_unsupported_item
from freezegun.api import FrozenDateTimeFactory
from multidict import CIMultiDict
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

ENTRY_ID: Final = "01JZMOBILEKEY000000000001"
SYSTEM_NAME: Final = "Test house"
USERNAME: Final = "User@example.com"
PASSWORD: Final = "secret-password"
ENTRY_DATA: Final = {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
# Prefix of the device identifiers and entity unique IDs of the test account.
UNIQUE_BASE: Final = USERNAME.lower()

# Identifiers of the items of the fixtures.
LOCK_FRONT_DOOR: Final = 101
LOCK_GARAGE: Final = 102
LOCK_CELLAR: Final = 103
LOCK_REMOVED: Final = 999
KEY_GUEST: Final = 301
KEY_EXPIRED: Final = 302
# Identifier given to the first key created by a test.
KEY_CREATED: Final = 303

# Endpoints of the cloud, naming the failures of FakeCloud together with the
# names of the commands, such as OpenLock.
AUTH: Final = "auth"
LOCKING_SYSTEM: Final = "locking_system"
_ENDPOINTS: Final = {ENDPOINT_AUTH: AUTH, ENDPOINT_SYSTEM_LOADLOCKING: LOCKING_SYSTEM}

_DTO: Final = "SimonsVoss.Soho.Services.UserGate"

type CloudResponse = (
    HTTPStatus
    | Exception
    | bytes
    | dict[str, Any]
    | list[Any]
    | AiohttpClientMockResponse
)


def dto(name: str) -> str:
    """Return the assembly-qualified name of a DTO type."""
    return f"{_DTO}.DTO.{name}, {_DTO}"


@dataclass(frozen=True, kw_only=True)
class CloudRequest:
    """A request received by the cloud."""

    name: str
    headers: dict[str, str]
    # Body as sent on the wire, the order of its properties being significant.
    body: str


class FakeCloud:
    """MobileKey cloud answering the HTTP sessions of Home Assistant.

    As the real one, it issues its cookies against the account credentials and
    rejects every other request without the session cookie it last issued. The
    cookies are stored by the jar of the session which received them.

    ``overrides`` replaces the response of an endpoint or command by an HTTP
    status, an exception raised by the HTTP client, a raw body, a payload or a
    whole HTTP response.
    """

    def __init__(self, aioclient_mock: AiohttpClientMocker) -> None:
        """Serve the fixtures to every session created from now on."""
        self.authorization = encode_basic_auth(USERNAME, PASSWORD)
        self.locking_system: dict[str, Any] = load_json_object_fixture(
            "locking_system.json"
        )
        self.key4friends: dict[str, Any] = load_json_object_fixture("key4friends.json")
        self.version = "2026-06-21T07:45:00.500000"
        self.overrides: dict[str, CloudResponse] = {}
        self.cookies = {
            COOKIE_AUTH: "",
            COOKIE_CLOUDFLARE_BOTMANAGEMENT: "; Max-Age=1800",
            COOKIE_CLOUDFLARE_USER_VID: "",
        }
        self.requests: list[CloudRequest] = []
        # Commands wait for this event before being acknowledged.
        self.acknowledge = Event()
        self.acknowledge.set()
        self._session_id: str | None = None
        create_session = aioclient_mock.create_session

        def create_cloud_session(loop: AbstractEventLoop) -> ClientSession:
            """Create a session bound to this cloud."""
            session = create_session(loop)

            async def request(
                method: str, url: str, **kwargs: Any
            ) -> AiohttpClientMockResponse:
                """Send a request, storing the cookies of the response."""
                response = await self._async_respond(session, method, url, **kwargs)
                session.cookie_jar.update_cookies_from_headers(
                    response.headers.getall(hdrs.SET_COOKIE, ()), URL(url)
                )
                return response

            object.__setattr__(session, "_request", request)
            return session

        aioclient_mock.create_session = create_cloud_session

    @property
    def locks(self) -> list[dict[str, Any]]:
        """Return the locks reported by the cloud."""
        return self.locking_system["locks"]

    @property
    def keys(self) -> list[dict[str, Any]]:
        """Return the Key4Friends keys reported by the cloud."""
        return self.key4friends["keys"]

    def count(self, name: str) -> int:
        """Return the number of requests received by an endpoint or command."""
        return sum(request.name == name for request in self.requests)

    def commands(self, name: str) -> list[dict[str, Any]]:
        """Return the payloads of a command, without its type and version."""
        return [
            {
                key: value
                for key, value in json_module.loads(request.body).items()
                if key not in ("$type", "version")
            }
            for request in self.requests
            if request.name == name
        ]

    def revoke_session(self) -> None:
        """Invalidate the session cookie issued last."""
        self._session_id = None

    async def _async_respond(
        self,
        session: ClientSession,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> AiohttpClientMockResponse:
        """Answer a request of a session."""
        if url == ENDPOINT_PERFORMREQUEST:
            assert json is not None
            name = json["$type"].split(",")[0].split(".")[-1].removesuffix("Request")
            await self.acknowledge.wait()
        else:
            name = _ENDPOINTS[url]
        self.requests.append(
            CloudRequest(name=name, headers=headers, body=json_module.dumps(json))
        )
        if (override := self.overrides.get(name)) is not None:
            return self._response(method, url, override)
        if name == AUTH:
            return self._login(method, url, headers)
        cookie = session.cookie_jar.filter_cookies(URL(url)).get(COOKIE_AUTH)
        if cookie is None or cookie.value != self._session_id:
            return self._response(method, url, HTTPStatus.UNAUTHORIZED)
        if name == LOCKING_SYSTEM:
            return self._response(method, url, self.locking_system)
        return self._response(method, url, self._execute(name, json or {}))

    @staticmethod
    def _response(
        method: str, url: str, response: CloudResponse
    ) -> AiohttpClientMockResponse:
        """Build an HTTP response."""
        if isinstance(response, Exception):
            raise response
        if isinstance(response, AiohttpClientMockResponse):
            return response
        if isinstance(response, HTTPStatus):
            return AiohttpClientMockResponse(method, URL(url), status=response)
        if isinstance(response, bytes):
            return AiohttpClientMockResponse(method, URL(url), response=response)
        return AiohttpClientMockResponse(method, URL(url), json=response)

    def _login(
        self, method: str, url: str, headers: dict[str, str]
    ) -> AiohttpClientMockResponse:
        """Issue the cookies of a new session against the account credentials."""
        if headers.get(hdrs.AUTHORIZATION) != self.authorization:
            return self._response(method, url, HTTPStatus.UNAUTHORIZED)
        self._session_id = f"session-{self.count(AUTH)}"
        return AiohttpClientMockResponse(
            method,
            URL(url),
            headers=CIMultiDict(
                (hdrs.SET_COOKIE, f"{name}={self._session_id}; Path=/; Secure{suffix}")
                for name, suffix in self.cookies.items()
            ),
        )

    def _execute(self, name: str, command: dict[str, Any]) -> dict[str, Any]:
        """Execute a command and return its response payload."""
        if name == "ListKey4Friends":
            return self.key4friends
        result: dict[str, Any] = {
            "$type": dto("OkResponse"),
            "versionInfo": {"version": self.version},
        }
        if name == "CreateKey4Friends":
            created = {"id": KEY_CREATED, "state": 1, **command}
            self.keys.append(created)
            return {
                **result,
                "$type": dto("CreateKey4FriendsResponse"),
                "key4FriendsID": created["id"],
            }
        if name == "DeleteKey4Friends":
            self.keys[:] = [
                key for key in self.keys if key["id"] != command["key4FriendsID"]
            ]
        if name == "UpdateKey4Friends":
            next(
                key for key in self.keys if key["id"] == command["key4FriendsID"]
            ).update(command)
        return result


def get_device(device_registry: dr.DeviceRegistry, slug: str) -> dr.DeviceEntry | None:
    """Return the device of an item of the test account."""
    return device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{UNIQUE_BASE}_{slug}"), ENTRY_ID
    )


async def async_poll(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, polls: int = 1
) -> None:
    """Let the coordinator poll the cloud a number of times."""
    for _ in range(polls):
        freezer.tick(timedelta(seconds=60))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable the loading of custom integrations."""


@pytest.fixture(autouse=True)
def forget_unsupported_items() -> None:
    """Forget the unsupported items already reported in the log."""
    _log_unsupported_item.cache_clear()


@pytest.fixture(name="frozen_time", autouse=True)
def frozen_time_fixture(freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """Freeze the clock during the validity of the current guest key."""
    freezer.move_to("2026-06-21 08:00:00+00:00")
    return freezer


@pytest.fixture(name="time_zone", autouse=True)
async def time_zone_fixture(hass: HomeAssistant) -> None:
    """Set a time zone away from UTC, which guest keys are expressed in."""
    await hass.config.async_set_time_zone("Europe/Paris")


@pytest.fixture(name="cloud", autouse=True)
def cloud_fixture(aioclient_mock: AiohttpClientMocker) -> FakeCloud:
    """Return the fake MobileKey cloud."""
    return FakeCloud(aioclient_mock)


@pytest.fixture(name="mock_config_entry")
def mock_config_entry_fixture() -> MockConfigEntry:
    """Return the config entry of the test account."""
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=ENTRY_ID,
        title=SYSTEM_NAME,
        unique_id=UNIQUE_BASE,
        data=ENTRY_DATA,
        version=1,
        minor_version=2,
    )


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Return the platforms set up by init_integration."""
    return _INTEGRATION_PLATFORMS


@pytest.fixture(name="init_integration")
async def init_integration_fixture(
    hass: HomeAssistant,
    cloud: FakeCloud,
    mock_config_entry: MockConfigEntry,
    platforms: list[Platform],
) -> AsyncGenerator[MockConfigEntry]:
    """Set up the test account with the requested platforms."""
    mock_config_entry.add_to_hass(hass)
    with patch("custom_components.simonsvoss_mobilekey.PLATFORMS", platforms):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        yield mock_config_entry


@pytest.fixture(name="mock_setup_entry")
def mock_setup_entry_fixture() -> Generator[AsyncMock]:
    """Prevent the config entry from being set up."""
    with patch(
        "custom_components.simonsvoss_mobilekey.async_setup_entry", return_value=True
    ) as mock_setup:
        yield mock_setup
