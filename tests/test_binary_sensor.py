"""Tests of the binary sensor platform of the MobileKey integration."""

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeCloud, async_poll

pytestmark = pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every binary sensor."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


@pytest.mark.parametrize(
    ("status", "door", "lock"),
    [
        (1, STATE_ON, STATE_ON),
        (2, STATE_OFF, STATE_OFF),
        (3, STATE_OFF, STATE_ON),
        (42, STATE_UNKNOWN, STATE_UNKNOWN),
    ],
)
async def test_door_status(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    status: int,
    door: str,
    lock: str,
) -> None:
    """Test the door and bolt states derived from the door monitoring.

    An undocumented status must never pass for a locked door.
    """
    cloud.locks[0]["components"][1]["doorStatus"] = status
    await init_integration.runtime_data.async_refresh()

    for entity_id, expected in (
        ("binary_sensor.front_door_door", door),
        ("binary_sensor.front_door_lock", lock),
    ):
        assert (state := hass.states.get(entity_id)) is not None
        assert state.state == expected


async def test_key_expires(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test that a key expires at the local time of its validity."""
    entity_id = "binary_sensor.weekend_guest_expired"
    # 23:59:59 in Paris.
    frozen_time.move_to("2026-06-23 21:58:00+00:00")
    await async_poll(hass, frozen_time)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_OFF

    await async_poll(hass, frozen_time)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_ON
