"""Tests of the diagnostics of the MobileKey integration."""

import json
from typing import Any

from custom_components.simonsvoss_mobilekey.const import CONF_USER_AGENT, DOMAIN
from custom_components.simonsvoss_mobilekey.diagnostics import (
    async_get_device_diagnostics,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import (
    ENTRY_ID,
    KEY_GUEST,
    PASSWORD,
    UNIQUE_BASE,
    USERNAME,
    FakeCloud,
    get_device,
)

pytestmark = pytest.mark.parametrize("platforms", [[]])

# Everything personal in the fixtures: the account, the guests and the holders
# of keys, their PIN codes, and the hardware identifiers of the installation.
SECRETS = (
    USERNAME,
    UNIQUE_BASE,
    PASSWORD,
    "guest@example.com",
    "Weekend guest",
    "Former guest",
    "Main entrance",
    "Ring twice",
    "Jane Holder",
    "John Holder",
    "4711",
    "4712",
    "CHIP-",
    "MKID-",
    "PHI-",
)


def _assert_no_secret(diagnostics: Any) -> None:
    """Check that a dump holds nothing personal."""
    text = json.dumps(diagnostics)
    assert [secret for secret in SECRETS if secret in text] == []


async def test_entry_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the dump of a whole account."""
    hass.config_entries.async_update_entry(
        init_integration, options={CONF_USER_AGENT: "MobileKey/9"}
    )
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    _assert_no_secret(diagnostics)
    assert diagnostics == snapshot

    # A lock can still be matched to its gateway, in both forms of the data.
    system: Any = diagnostics["system"]
    raw: Any = diagnostics["raw"]
    chip_id = system["smart_bridges"]["10"]["chip_id"]
    assert system["locks"]["101"]["network"]["parent_chip_id"] == chip_id
    assert raw["locking_system"]["smartBridges"][1]["chipID"] == chip_id


@pytest.mark.parametrize(
    "slug",
    ["lock_101", "smartbridge_11", "identmedium_201", f"key4friends_{KEY_GUEST}"],
)
async def test_device_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    slug: str,
) -> None:
    """Test the dump of each kind of device."""
    device = get_device(device_registry, slug)
    assert device is not None
    diagnostics = await get_diagnostics_for_device(
        hass, hass_client, init_integration, device
    )

    _assert_no_secret(diagnostics)
    assert diagnostics == snapshot


async def test_installation_device_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that the device of the installation gives the whole account."""
    device = get_device(device_registry, "system")
    assert device is not None

    assert await get_diagnostics_for_device(
        hass, hass_client, init_integration, device
    ) == await get_diagnostics_for_config_entry(hass, hass_client, init_integration)


@pytest.mark.parametrize("raw", [None, {}])
async def test_vanished_key(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    raw: dict[str, Any] | None,
) -> None:
    """Test a device whose item is neither in the data nor in the payloads."""
    device = get_device(device_registry, f"key4friends_{KEY_GUEST}")
    assert device is not None
    coordinator = init_integration.runtime_data
    coordinator.async_drop_key4friends(KEY_GUEST)
    coordinator.client._raw_key4friends = raw
    coordinator.client._raw_locking_system = raw

    assert await async_get_device_diagnostics(hass, init_integration, device) == {
        "type": "key4friends",
        "item": None,
        "raw": None,
    }


async def test_unknown_device(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device of the entry standing for no known item."""
    device = device_registry.async_get_or_create(
        config_entry_id=ENTRY_ID, identifiers={(DOMAIN, f"{UNIQUE_BASE}_other_1")}
    )

    assert await async_get_device_diagnostics(hass, init_integration, device) == {
        "type": None,
        "item": None,
        "raw": None,
    }


async def test_malformed_identifier(
    hass: HomeAssistant,
    cloud: FakeCloud,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test that an identifier which is not a text is erased."""
    cloud.locking_system["phi"] = 123456
    await init_integration.runtime_data.async_refresh()

    diagnostics: Any = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )
    assert diagnostics["raw"]["locking_system"]["phi"] == "**REDACTED**"
