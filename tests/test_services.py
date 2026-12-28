"""Tests of the actions managing the guest keys."""

from http import HTTPStatus
from typing import Any

from custom_components.simonsvoss_mobilekey.const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_LOCK_NAMES,
    ATTR_LOCKS,
    ATTR_VALID_FROM,
    ATTR_VALID_TO,
    DOMAIN,
    SERVICE_KEY4FRIENDS_CREATE,
    SERVICE_KEY4FRIENDS_DELETE,
    SERVICE_KEY4FRIENDS_GET,
    SERVICE_KEY4FRIENDS_LIST,
    SERVICE_KEY4FRIENDS_UPDATE,
)
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import ATTR_DEVICE_ID, CONF_EMAIL, CONF_LANGUAGE, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .conftest import (
    ENTRY_ID,
    KEY_CREATED,
    KEY_EXPIRED,
    KEY_GUEST,
    LOCK_FRONT_DOOR,
    LOCK_GARAGE,
    LOCK_REMOVED,
    FakeCloud,
    get_device,
)

pytestmark = [
    pytest.mark.parametrize("platforms", [[]]),
    pytest.mark.usefixtures("init_integration"),
]

NEW_KEY = {
    ATTR_CONFIG_ENTRY_ID: ENTRY_ID,
    CONF_NAME: "Plumber",
    CONF_EMAIL: "plumber@example.com",
    CONF_LANGUAGE: "fr",
    ATTR_VALID_FROM: "2026-06-22 08:00:00",
    # The offset is converted to the time zone of the instance.
    ATTR_VALID_TO: "2026-06-22T16:00:00+00:00",
}


@pytest.fixture(name="device_ids")
def device_ids_fixture(
    init_integration: MockConfigEntry, device_registry: dr.DeviceRegistry
) -> dict[str, str]:
    """Return the device IDs of the items of the test account."""
    return {
        slug: device.id
        for slug in (
            "system",
            f"lock_{LOCK_FRONT_DOOR}",
            f"lock_{LOCK_GARAGE}",
            f"key4friends_{KEY_GUEST}",
            f"key4friends_{KEY_EXPIRED}",
        )
        if (device := get_device(device_registry, slug)) is not None
    }


@pytest.fixture(name="front_door")
def front_door_fixture(device_ids: dict[str, str]) -> str:
    """Return the device ID of the front door."""
    return device_ids[f"lock_{LOCK_FRONT_DOOR}"]


@pytest.fixture(name="garage")
def garage_fixture(device_ids: dict[str, str]) -> str:
    """Return the device ID of the garage."""
    return device_ids[f"lock_{LOCK_GARAGE}"]


@pytest.fixture(name="guest_key")
def guest_key_fixture(device_ids: dict[str, str]) -> str:
    """Return the device ID of the current guest key."""
    return device_ids[f"key4friends_{KEY_GUEST}"]


async def _async_call(
    hass: HomeAssistant, action: str, data: dict[str, Any], *, response: bool = True
) -> Any:
    """Call an action."""
    return await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=response
    )


async def test_list(hass: HomeAssistant, device_ids: dict[str, str]) -> None:
    """Test the details returned for each key, in the order of their IDs."""
    assert await _async_call(
        hass, SERVICE_KEY4FRIENDS_LIST, {ATTR_CONFIG_ENTRY_ID: ENTRY_ID}
    ) == {
        "keys": [
            {
                "id": KEY_GUEST,
                "device_id": device_ids[f"key4friends_{KEY_GUEST}"],
                "name": "Weekend guest",
                "email": "guest@example.com",
                "language": "en",
                "valid_from": "2026-06-20T12:00:00+02:00",
                "valid_to": "2026-06-23T23:59:59+02:00",
                "expired": False,
                "authorized_locks": [
                    {
                        "id": LOCK_FRONT_DOOR,
                        "name": "Front door",
                        "custom_name": "Main entrance",
                    },
                    {"id": LOCK_GARAGE, "name": "Garage", "custom_name": "Garage"},
                ],
            },
            {
                "id": KEY_EXPIRED,
                "device_id": device_ids[f"key4friends_{KEY_EXPIRED}"],
                "name": "Former guest",
                "email": None,
                "language": "es",
                "valid_from": "2026-06-01T12:00:00+02:00",
                "valid_to": "2026-06-10T23:59:59+02:00",
                "expired": True,
                "authorized_locks": [
                    {"id": LOCK_REMOVED, "name": None, "custom_name": "Old shed"}
                ],
            },
        ]
    }


async def test_get_key_without_validity(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    guest_key: str,
) -> None:
    """Test that unknown dates are reported as such."""
    cloud.keys[0]["expirationSettings"] = None
    await init_integration.runtime_data.async_refresh()

    key = await _async_call(hass, SERVICE_KEY4FRIENDS_GET, {ATTR_DEVICE_ID: guest_key})
    assert (key["valid_from"], key["valid_to"], key["expired"]) == (None, None, None)


async def test_create(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_registry: dr.DeviceRegistry,
    front_door: str,
    garage: str,
) -> None:
    """Test the creation of a key, whose device is available at once."""
    key = await _async_call(
        hass,
        SERVICE_KEY4FRIENDS_CREATE,
        {
            **NEW_KEY,
            ATTR_LOCKS: [front_door, garage, front_door],
            ATTR_LOCK_NAMES: {front_door: " Main entrance "},
        },
    )

    assert cloud.commands("CreateKey4Friends") == [
        {
            "name": "Plumber",
            "email": "plumber@example.com",
            "language": "fr",
            "expirationSettings": {
                "validFrom": "2026-06-22T08:00:00",
                "validTo": "2026-06-22T18:00:00",
            },
            "authorizations": [
                {"lockID": LOCK_FRONT_DOOR, "name": "Main entrance"},
                {"lockID": LOCK_GARAGE, "name": "Garage"},
            ],
        }
    ]
    device = get_device(device_registry, f"key4friends_{KEY_CREATED}")
    assert device is not None
    assert key["id"] == KEY_CREATED
    assert key["device_id"] == device.id


async def test_create_without_response(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """Test a creation whose result is not requested, for no lock yet."""
    assert (
        await _async_call(hass, SERVICE_KEY4FRIENDS_CREATE, NEW_KEY, response=False)
        is None
    )
    assert cloud.commands("CreateKey4Friends")[0]["authorizations"] == []


async def test_update_keeps_omitted_fields(
    hass: HomeAssistant, cloud: FakeCloud, guest_key: str
) -> None:
    """Test that only the given field changes."""
    key = await _async_call(
        hass,
        SERVICE_KEY4FRIENDS_UPDATE,
        {ATTR_DEVICE_ID: guest_key, ATTR_VALID_TO: "2026-06-24 12:00:00"},
    )

    assert key["valid_to"] == "2026-06-24T12:00:00+02:00"
    assert cloud.commands("UpdateKey4Friends") == [
        {
            "key4FriendsID": KEY_GUEST,
            "name": "Weekend guest",
            "language": "en",
            "expirationSettings": {
                "validFrom": "2026-06-20T12:00:00",
                "validTo": "2026-06-24T12:00:00",
            },
            "authorizations": [
                {"lockID": LOCK_GARAGE, "name": "Garage", "notes": ""},
                {
                    "lockID": LOCK_FRONT_DOOR,
                    "name": "Main entrance",
                    "notes": "Ring twice",
                },
            ],
            "silent": False,
        }
    ]


async def test_update_replaces_the_locks(
    hass: HomeAssistant, cloud: FakeCloud, guest_key: str, garage: str
) -> None:
    """Test that the given locks are the only ones left."""
    assert (
        await _async_call(
            hass,
            SERVICE_KEY4FRIENDS_UPDATE,
            {
                ATTR_DEVICE_ID: guest_key,
                ATTR_LOCKS: garage,
                ATTR_LOCK_NAMES: {garage: "Bikes"},
            },
            response=False,
        )
        is None
    )
    assert cloud.commands("UpdateKey4Friends")[0]["authorizations"] == [
        {"lockID": LOCK_GARAGE, "name": "Bikes", "notes": ""}
    ]


async def test_unchanged_key_is_not_sent(
    hass: HomeAssistant, cloud: FakeCloud, guest_key: str
) -> None:
    """Test that the guest is not notified of nothing."""
    await _async_call(
        hass,
        SERVICE_KEY4FRIENDS_UPDATE,
        {ATTR_DEVICE_ID: guest_key, CONF_NAME: "Weekend guest"},
    )
    assert cloud.count("UpdateKey4Friends") == 0


async def test_delete(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_registry: dr.DeviceRegistry,
    guest_key: str,
) -> None:
    """Test that the key and its device disappear together."""
    await _async_call(
        hass, SERVICE_KEY4FRIENDS_DELETE, {ATTR_DEVICE_ID: guest_key}, response=False
    )

    assert cloud.commands("DeleteKey4Friends") == [
        {"key4FriendsID": KEY_GUEST, "silent": False}
    ]
    assert device_registry.async_get(guest_key) is None


@pytest.mark.parametrize(
    ("action", "command", "translation_key"),
    [
        (SERVICE_KEY4FRIENDS_CREATE, "CreateKey4Friends", "key4friends_save_failed"),
        (SERVICE_KEY4FRIENDS_UPDATE, "UpdateKey4Friends", "key4friends_save_failed"),
        (SERVICE_KEY4FRIENDS_DELETE, "DeleteKey4Friends", "key4friends_delete_failed"),
    ],
)
async def test_cloud_failure(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    guest_key: str,
    action: str,
    command: str,
    translation_key: str,
) -> None:
    """Test that a failed action is reported and changes nothing locally."""
    keys = dict(init_integration.runtime_data.data.key4friends)
    cloud.overrides[command] = HTTPStatus.BAD_GATEWAY
    data = {
        SERVICE_KEY4FRIENDS_CREATE: NEW_KEY,
        SERVICE_KEY4FRIENDS_UPDATE: {ATTR_DEVICE_ID: guest_key, CONF_NAME: "Plumber"},
        SERVICE_KEY4FRIENDS_DELETE: {ATTR_DEVICE_ID: guest_key},
    }[action]

    with pytest.raises(HomeAssistantError) as error:
        await _async_call(hass, action, data, response=False)
    assert error.value.translation_key == translation_key
    assert init_integration.runtime_data.data.key4friends == keys
    assert device_registry.async_get(guest_key) is not None


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({CONF_NAME: "  "}, id="blank_name"),
        pytest.param({CONF_LANGUAGE: "es"}, id="unsupported_language"),
        pytest.param({ATTR_VALID_FROM: "today"}, id="malformed_date"),
    ],
)
async def test_invalid_data(
    hass: HomeAssistant, cloud: FakeCloud, data: dict[str, str]
) -> None:
    """Test data rejected by the schema of the action."""
    with pytest.raises(probatio.Invalid):
        await _async_call(hass, SERVICE_KEY4FRIENDS_CREATE, {**NEW_KEY, **data})
    assert cloud.count("CreateKey4Friends") == 0


@pytest.mark.parametrize(
    ("data", "translation_key"),
    [
        pytest.param(
            {ATTR_CONFIG_ENTRY_ID: "unknown"}, "entry_not_found", id="unknown_account"
        ),
        pytest.param(
            {ATTR_VALID_TO: "2026-06-22 08:00:00"},
            "invalid_validity_window",
            id="empty_validity",
        ),
        pytest.param({ATTR_LOCKS: ["unknown"]}, "device_not_found", id="unknown_lock"),
        pytest.param({ATTR_LOCKS: ["system"]}, "not_a_lock", id="not_a_lock"),
        pytest.param(
            {
                ATTR_LOCKS: [f"lock_{LOCK_GARAGE}"],
                ATTR_LOCK_NAMES: {f"lock_{LOCK_FRONT_DOOR}": "Main entrance"},
            },
            "custom_name_not_authorized",
            id="name_of_another_lock",
        ),
        pytest.param(
            {ATTR_LOCK_NAMES: {"unknown": "Main entrance"}},
            "device_not_found",
            id="name_of_an_unknown_lock",
        ),
    ],
)
async def test_creation_refused(
    hass: HomeAssistant,
    cloud: FakeCloud,
    device_ids: dict[str, str],
    data: dict[str, Any],
    translation_key: str,
) -> None:
    """Test inconsistent requests, whose devices are given by their slug."""
    data = dict(data)
    if ATTR_LOCKS in data:
        data[ATTR_LOCKS] = [device_ids.get(slug, slug) for slug in data[ATTR_LOCKS]]
    if ATTR_LOCK_NAMES in data:
        data[ATTR_LOCK_NAMES] = {
            device_ids.get(slug, slug): name
            for slug, name in data[ATTR_LOCK_NAMES].items()
        }

    with pytest.raises(ServiceValidationError) as error:
        await _async_call(hass, SERVICE_KEY4FRIENDS_CREATE, {**NEW_KEY, **data})
    assert error.value.translation_key == translation_key
    assert cloud.count("CreateKey4Friends") == 0


@pytest.mark.parametrize(
    ("slug", "translation_key"),
    [
        ("unknown", "device_not_found"),
        ("system", "key4friends_not_found"),
        (f"lock_{LOCK_GARAGE}", "key4friends_not_found"),
    ],
)
async def test_device_without_key(
    hass: HomeAssistant, device_ids: dict[str, str], slug: str, translation_key: str
) -> None:
    """Test devices which stand for no guest key."""
    with pytest.raises(ServiceValidationError) as error:
        await _async_call(
            hass,
            SERVICE_KEY4FRIENDS_GET,
            {ATTR_DEVICE_ID: device_ids.get(slug, slug)},
        )
    assert error.value.translation_key == translation_key


async def test_vanished_key(
    hass: HomeAssistant, init_integration: MockConfigEntry, guest_key: str
) -> None:
    """Test a key deleted while its device is still registered."""
    init_integration.runtime_data.async_drop_key4friends(KEY_GUEST)

    with pytest.raises(ServiceValidationError) as error:
        await _async_call(hass, SERVICE_KEY4FRIENDS_GET, {ATTR_DEVICE_ID: guest_key})
    assert error.value.translation_key == "key4friends_not_found"


async def test_other_integrations(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, front_door: str
) -> None:
    """Test that the entries and devices of other integrations are refused."""
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "1")}
    )

    with pytest.raises(ServiceValidationError) as error:
        await _async_call(
            hass, SERVICE_KEY4FRIENDS_LIST, {ATTR_CONFIG_ENTRY_ID: other.entry_id}
        )
    assert error.value.translation_key == "entry_not_found"
    with pytest.raises(ServiceValidationError) as error:
        await _async_call(hass, SERVICE_KEY4FRIENDS_GET, {ATTR_DEVICE_ID: device.id})
    assert error.value.translation_key == "device_not_found"
    with pytest.raises(ServiceValidationError) as error:
        await _async_call(
            hass, SERVICE_KEY4FRIENDS_CREATE, {**NEW_KEY, ATTR_LOCKS: [device.id]}
        )
    assert error.value.translation_key == "not_a_lock"


async def test_key_without_complete_validity(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    guest_key: str,
) -> None:
    """Test that both bounds are needed when the cloud reports none."""
    cloud.keys[0]["expirationSettings"] = None
    await init_integration.runtime_data.async_refresh()

    with pytest.raises(ServiceValidationError) as error:
        await _async_call(
            hass,
            SERVICE_KEY4FRIENDS_UPDATE,
            {ATTR_DEVICE_ID: guest_key, ATTR_VALID_TO: "2026-06-24 12:00:00"},
        )
    assert error.value.translation_key == "incomplete_validity_window"


async def test_unloaded_entry(
    hass: HomeAssistant, init_integration: MockConfigEntry, guest_key: str
) -> None:
    """Test that an unloaded account is named in the error."""
    await hass.config_entries.async_unload(init_integration.entry_id)

    for action, data in (
        (SERVICE_KEY4FRIENDS_LIST, {ATTR_CONFIG_ENTRY_ID: ENTRY_ID}),
        (SERVICE_KEY4FRIENDS_GET, {ATTR_DEVICE_ID: guest_key}),
    ):
        with pytest.raises(ServiceValidationError) as error:
            await _async_call(hass, action, data)
        assert error.value.translation_key == "entry_not_loaded"
        assert error.value.translation_placeholders == {"title": "Test house"}
