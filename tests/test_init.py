"""Tests of the setup, migration and removal of the MobileKey integration."""

from http import HTTPStatus

from aiohttp import hdrs
from custom_components.simonsvoss_mobilekey.const import (
    CONF_USER_AGENT,
    DOMAIN,
    SERVICE_KEY4FRIENDS_LIST,
    USER_AGENT_DEFAULT,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .conftest import (
    AUTH,
    ENTRY_DATA,
    KEY_GUEST,
    LOCKING_SYSTEM,
    SYSTEM_NAME,
    UNIQUE_BASE,
    FakeCloud,
    async_poll,
    get_device,
)


async def _async_remove_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device: dr.DeviceEntry,
) -> bool:
    """Remove a device as its page does, and return whether it was accepted."""
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    await hass.async_block_till_done()
    return response["success"]


async def test_actions_without_entry(hass: HomeAssistant) -> None:
    """Test that the actions are registered while no account is configured."""
    assert await async_setup_component(hass, DOMAIN, {})
    assert hass.services.has_service(DOMAIN, SERVICE_KEY4FRIENDS_LIST)


async def test_load_and_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the life cycle of an entry."""
    assert init_integration.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize("name", [AUTH, LOCKING_SYSTEM, "ListKey4Friends"])
async def test_setup_retried_while_the_cloud_is_unreachable(
    hass: HomeAssistant, cloud: FakeCloud, mock_config_entry: MockConfigEntry, name: str
) -> None:
    """Test that the first failure is not absorbed."""
    cloud.overrides[name] = HTTPStatus.BAD_GATEWAY
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_with_rejected_credentials(
    hass: HomeAssistant, cloud: FakeCloud, mock_config_entry: MockConfigEntry
) -> None:
    """Test that rejected credentials ask for the new password."""
    cloud.overrides[AUTH] = HTTPStatus.UNAUTHORIZED
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH


async def test_migration_drops_the_polling_interval(hass: HomeAssistant) -> None:
    """Test the migration of an entry of the schema 1.1."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=SYSTEM_NAME,
        unique_id=UNIQUE_BASE,
        data=ENTRY_DATA,
        options={CONF_SCAN_INTERVAL: 30, CONF_USER_AGENT: "MobileKey/9"},
        version=1,
        minor_version=1,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    assert (entry.version, entry.minor_version) == (1, 2)
    assert entry.options == {CONF_USER_AGENT: "MobileKey/9"}


@pytest.mark.parametrize(
    ("version", "minor_version", "state"),
    [
        pytest.param(1, 3, ConfigEntryState.LOADED, id="compatible"),
        pytest.param(2, 1, ConfigEntryState.MIGRATION_ERROR, id="incompatible"),
    ],
)
async def test_entry_of_a_later_version(
    hass: HomeAssistant, version: int, minor_version: int, state: ConfigEntryState
) -> None:
    """Test that an entry written by a later version is left alone."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=UNIQUE_BASE,
        data=ENTRY_DATA,
        version=version,
        minor_version=minor_version,
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is state
    assert (entry.version, entry.minor_version) == (version, minor_version)


async def test_user_agent_applied_without_reload(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that a new user agent is sent from the next request."""
    assert cloud.requests[-1].headers[hdrs.USER_AGENT] == USER_AGENT_DEFAULT

    hass.config_entries.async_update_entry(
        init_integration, options={CONF_USER_AGENT: "MobileKey/9"}
    )
    await hass.async_block_till_done()
    await async_poll(hass, frozen_time)

    assert cloud.requests[-1].headers[hdrs.USER_AGENT] == "MobileKey/9"
    assert cloud.count(AUTH) == 1


@pytest.mark.parametrize("platforms", [[]])
async def test_devices(
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the devices and the gateway each one is connected through."""
    devices = dr.async_entries_for_config_entry(
        device_registry, init_integration.entry_id
    )
    names = {device.id: device.name for device in devices}

    assert {device.name: names.get(device.via_device_id) for device in devices} == {
        "Test house": None,
        "Gateway": "Test house",
        "Repeater": "Gateway",
        "Front door": "Gateway",
        "Garage": "Repeater",
        "Cellar": None,
        "Jane Holder": None,
        "John Holder": None,
        "Weekend guest": None,
        "Former guest": None,
    }
    for device in devices:
        assert device == snapshot(name=device.name)


@pytest.mark.usefixtures("init_integration")
async def test_devices_without_deprecated_use(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the devices are described the way Home Assistant expects."""
    assert not [
        record.message
        for record in caplog.get_records("setup")
        if "Detected that custom integration" in record.message
    ]


async def test_lock_without_components(
    hass: HomeAssistant,
    cloud: FakeCloud,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a lock of which only the name is known."""
    cloud.locks[0]["components"] = []
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = get_device(device_registry, "lock_101")
    assert device is not None
    assert (device.name, device.model, device.serial_number) == (
        "Front door",
        None,
        None,
    )
    assert hass.states.get("button.front_door_open") is not None
    assert hass.states.get("binary_sensor.front_door_battery") is None


async def test_installation_device_cannot_be_removed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that the device carrying the system entities is permanent."""
    device = get_device(device_registry, "system")
    assert device is not None

    assert not await _async_remove_device(hass, hass_ws_client, device)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_removed_lock_comes_back_while_reported(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that removing a lock changes nothing in MobileKey."""
    device = get_device(device_registry, "lock_101")
    assert device is not None
    requests = len(cloud.requests)

    assert await _async_remove_device(hass, hass_ws_client, device)
    assert get_device(device_registry, "lock_101") is None
    assert hass.states.get("binary_sensor.front_door_door") is None
    assert len(cloud.requests) == requests

    await async_poll(hass, frozen_time)
    assert get_device(device_registry, "lock_101") is not None
    assert hass.states.get("binary_sensor.front_door_door") is not None


async def test_removing_a_guest_key_revokes_it(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that the key is deleted from MobileKey along with its device."""
    device = get_device(device_registry, f"key4friends_{KEY_GUEST}")
    assert device is not None

    assert await _async_remove_device(hass, hass_ws_client, device)
    assert cloud.commands("DeleteKey4Friends") == [
        {"key4FriendsID": KEY_GUEST, "silent": False}
    ]

    await async_poll(hass, frozen_time)
    assert get_device(device_registry, f"key4friends_{KEY_GUEST}") is None


async def test_guest_key_kept_when_the_cloud_refuses(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a device is never removed while its key still opens doors."""
    cloud.overrides["DeleteKey4Friends"] = HTTPStatus.BAD_GATEWAY
    device = get_device(device_registry, f"key4friends_{KEY_GUEST}")
    assert device is not None

    assert not await _async_remove_device(hass, hass_ws_client, device)
    assert get_device(device_registry, f"key4friends_{KEY_GUEST}") is not None
    assert KEY_GUEST in init_integration.runtime_data.data.key4friends


async def test_guest_key_not_removable_while_unloaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a key which cannot be revoked keeps its device."""
    device = get_device(device_registry, f"key4friends_{KEY_GUEST}")
    assert device is not None
    await hass.config_entries.async_unload(init_integration.entry_id)

    assert not await _async_remove_device(hass, hass_ws_client, device)
    assert get_device(device_registry, f"key4friends_{KEY_GUEST}") is not None


async def test_device_of_a_vanished_guest_key(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the removal of a device whose key is already gone."""
    init_integration.runtime_data.async_drop_key4friends(KEY_GUEST)
    device = get_device(device_registry, f"key4friends_{KEY_GUEST}")
    assert device is not None

    assert await _async_remove_device(hass, hass_ws_client, device)
    assert cloud.count("DeleteKey4Friends") == 0
