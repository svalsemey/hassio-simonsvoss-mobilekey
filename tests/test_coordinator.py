"""Tests of the polling of the MobileKey cloud."""

from copy import deepcopy
from http import HTTPStatus
import logging

from aiohttp import ClientConnectionError
from custom_components.simonsvoss_mobilekey.const import DOMAIN
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    AUTH,
    KEY_EXPIRED,
    LOCK_FRONT_DOOR,
    LOCKING_SYSTEM,
    CloudResponse,
    FakeCloud,
    async_poll,
    get_device,
)

DOOR = "binary_sensor.front_door_door"
HEALTH = "binary_sensor.test_house_last_api_call_successful"


def _state(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the state of an entity, if it exists."""
    return None if (state := hass.states.get(entity_id)) is None else state.state


@pytest.mark.parametrize("name", [LOCKING_SYSTEM, "ListKey4Friends"])
@pytest.mark.parametrize(
    "failure", [HTTPStatus.BAD_GATEWAY, TimeoutError(), ClientConnectionError()]
)
async def test_unavailable_after_three_failed_polls(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    name: str,
    failure: CloudResponse,
) -> None:
    """Test that a hiccup is absorbed, and an outage reported once."""
    cloud.overrides[name] = failure

    # The health sensor reports the first failure, the other entities wait.
    await async_poll(hass, frozen_time, 2)
    assert _state(hass, HEALTH) == STATE_OFF
    assert _state(hass, DOOR) == STATE_OFF

    await async_poll(hass, frozen_time)
    assert _state(hass, DOOR) == STATE_UNAVAILABLE
    assert _state(hass, "sensor.weekend_guest_valid_until") == STATE_UNAVAILABLE
    assert _state(hass, "button.front_door_open") == STATE_UNAVAILABLE

    # What tells about the outage, and what ends it, remain usable.
    assert _state(hass, HEALTH) == STATE_OFF
    assert _state(hass, "button.test_house_refresh") == STATE_UNKNOWN

    await async_poll(hass, frozen_time, 3)
    assert caplog.text.count("Error fetching simonsvoss_mobilekey data") == 1

    del cloud.overrides[name]
    await async_poll(hass, frozen_time)
    assert _state(hass, HEALTH) == STATE_ON
    assert _state(hass, DOOR) == STATE_OFF
    assert "Fetching simonsvoss_mobilekey data recovered" in caplog.text


async def test_only_consecutive_failures_count(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that a successful poll restores the whole tolerance."""
    for _ in range(3):
        cloud.overrides[LOCKING_SYSTEM] = HTTPStatus.BAD_GATEWAY
        await async_poll(hass, frozen_time, 2)
        assert _state(hass, DOOR) == STATE_OFF
        del cloud.overrides[LOCKING_SYSTEM]
        await async_poll(hass, frozen_time)


async def test_changed_password(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that rejected credentials are never absorbed."""
    cloud.revoke_session()
    cloud.overrides[AUTH] = HTTPStatus.UNAUTHORIZED
    await async_poll(hass, frozen_time)

    assert _state(hass, DOOR) == STATE_UNAVAILABLE
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH


async def test_items_added_and_removed(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that the devices follow the installation without a restart."""
    lock = deepcopy(cloud.locks[0])
    cloud.locks[:] = [{**lock, "id": 110, "name": "Attic"}]
    cloud.keys[:] = [key for key in cloud.keys if key["id"] != KEY_EXPIRED]
    await async_poll(hass, frozen_time)

    names = {
        device.name
        for device in dr.async_entries_for_config_entry(
            device_registry, init_integration.entry_id
        )
    }
    assert "Attic" in names
    assert not names & {"Front door", "Garage", "Cellar", "Former guest"}
    assert _state(hass, "binary_sensor.attic_door") == STATE_OFF
    assert entity_registry.async_get(DOOR) is None

    # A lock enrolled again gets its entities back.
    cloud.locks.append(lock)
    await async_poll(hass, frozen_time)
    assert _state(hass, DOOR) == STATE_OFF


async def test_renamed_lock(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that a lock renamed in MobileKey is renamed in Home Assistant."""
    cloud.locks[0]["name"] = "Main door"
    await async_poll(hass, frozen_time)

    device = get_device(device_registry, f"lock_{LOCK_FRONT_DOOR}")
    assert device is not None
    assert device.name == "Main door"


async def test_debug_log_holds_no_personal_data(
    hass: HomeAssistant,
    cloud: FakeCloud,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the log a user attaches to an issue."""
    caplog.set_level(logging.WARNING)
    caplog.set_level(logging.DEBUG, "custom_components.simonsvoss_mobilekey")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert "Performing request" in caplog.text
    for secret in ("4711", "guest@example.com", "Weekend guest", "secret-password"):
        assert secret not in caplog.text
