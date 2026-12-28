"""Tests of the button platform of the MobileKey integration."""

import asyncio
from http import HTTPStatus

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import LOCK_GARAGE, LOCKING_SYSTEM, FakeCloud

pytestmark = pytest.mark.parametrize("platforms", [[Platform.BUTTON]])

OPEN = "button.garage_open"


async def _async_press(hass: HomeAssistant, entity_id: str) -> None:
    """Press a button."""
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


def _state(hass: HomeAssistant, entity_id: str) -> str:
    """Return the state of an entity."""
    assert (state := hass.states.get(entity_id)) is not None
    return state.state


async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every button."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "command"),
    [
        (OPEN, "OpenLock"),
        ("button.garage_read_access_list", "ReadAuditTrail"),
        ("button.garage_reset_doormonitoring_state", "ResetDMState"),
    ],
)
async def test_lock_command(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    command: str,
) -> None:
    """Test that a command is sent once, then its effects are fetched."""
    await _async_press(hass, entity_id)
    await hass.async_block_till_done()

    assert cloud.commands(command) == [{"lockID": LOCK_GARAGE}]
    assert cloud.count(LOCKING_SYSTEM) == 2


async def test_command_in_flight(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test that a door is not opened twice while the lock is being reached."""
    cloud.acknowledge.clear()
    press = hass.async_create_task(_async_press(hass, OPEN))
    await asyncio.sleep(0)
    while _state(hass, OPEN) != STATE_UNAVAILABLE:
        await asyncio.sleep(0)
    await _async_press(hass, OPEN)

    cloud.acknowledge.set()
    await press
    assert _state(hass, OPEN) != STATE_UNAVAILABLE
    assert cloud.count("OpenLock") == 1


async def test_failed_command(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test that a failure is reported and the button usable again."""
    cloud.overrides["OpenLock"] = HTTPStatus.BAD_GATEWAY

    with pytest.raises(HomeAssistantError) as error:
        await _async_press(hass, OPEN)
    assert error.value.translation_key == "lock_command_failed"
    assert error.value.translation_placeholders == {"name": "Garage"}
    assert _state(hass, OPEN) != STATE_UNAVAILABLE


async def test_door_monitoring_reset_only_when_needed(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that a lock without anything to reset does not offer it."""
    assert _state(hass, "button.garage_reset_doormonitoring_state") == STATE_UNKNOWN
    assert (
        _state(hass, "button.front_door_reset_doormonitoring_state")
        == STATE_UNAVAILABLE
    )
    assert hass.states.get("button.cellar_reset_doormonitoring_state") is None


async def test_refresh(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that repeated presses are merged."""
    for _ in range(5):
        await _async_press(hass, "button.test_house_refresh")
    await hass.async_block_till_done()
    assert cloud.count(LOCKING_SYSTEM) == 2

    freezer.tick(11)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert cloud.count(LOCKING_SYSTEM) == 3
