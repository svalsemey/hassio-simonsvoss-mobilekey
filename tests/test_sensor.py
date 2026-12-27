"""Tests of the sensor platform of the MobileKey integration."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import FakeCloud

pytestmark = pytest.mark.parametrize("platforms", [[Platform.SENSOR]])


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every sensor."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


async def test_entities_disabled_by_default(
    init_integration: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    """Test that the constant identifiers have to be asked for."""
    assert {
        entry.translation_key
        for entry in er.async_entries_for_config_entry(
            entity_registry, init_integration.entry_id
        )
        if entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    } == {"lock_id", "mobile_key_id", "ident_medium_id", "key4friends_id"}


async def test_undocumented_values(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test that a value unknown to the models has no state."""
    _, door, network = cloud.locks[0]["components"]
    network["quality"] = 42
    del door["settings"]["openTooLongTimeout"]
    cloud.locking_system["version"] = None
    init_integration.runtime_data.client._version = None
    cloud.key4friends["versionInfo"] = None
    await init_integration.runtime_data.async_refresh()

    for entity_id in (
        "sensor.front_door_signal_quality",
        "sensor.front_door_door_open_alert_delay",
        "sensor.test_house_last_update",
    ):
        assert (state := hass.states.get(entity_id)) is not None
        assert state.state == STATE_UNKNOWN
