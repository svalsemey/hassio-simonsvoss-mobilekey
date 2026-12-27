"""Tests of the models of the MobileKey cloud API."""

import logging
from typing import Any

from custom_components.simonsvoss_mobilekey.models import (
    MobileKeyDoorOpenAlertDelay,
    MobileKeyDoorStatus,
    MobileKeyLockingSystem,
    MobileKeySignalQuality,
    parse_api_items,
)
import pytest

from .conftest import LOCK_CELLAR, LOCK_FRONT_DOOR, LOCK_GARAGE, FakeCloud, dto


@pytest.fixture(name="payload")
def payload_fixture(cloud: FakeCloud) -> dict[str, Any]:
    """Return the payload of the locking system."""
    return cloud.locking_system


def test_components_are_matched_on_their_type(payload: dict[str, Any]) -> None:
    """Test locks reporting their components in another order, or not at all."""
    locks = MobileKeyLockingSystem.from_api(payload).locks

    garage = locks[LOCK_GARAGE]
    assert garage.core is not None
    assert garage.core.phi == "PHI-0102"
    assert garage.door is not None
    assert garage.door.door_status is MobileKeyDoorStatus.OPEN
    assert garage.network is not None
    assert garage.network.parent_chip_id == "CHIP-0011"
    assert garage.break_in
    assert locks[LOCK_CELLAR].door is None
    assert locks[LOCK_CELLAR].network is None


def test_corrupted_order_code(payload: dict[str, Any]) -> None:
    """Test that control characters are stripped from an order code."""
    core = MobileKeyLockingSystem.from_api(payload).locks[LOCK_GARAGE].core

    assert core is not None
    assert core.order_code == "MK.TEST.CYL"


def test_unsupported_item_is_skipped_and_logged_once(
    payload: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a keypad does not prevent the other locks from loading."""
    caplog.set_level(logging.DEBUG)
    for _ in range(2):
        system = MobileKeyLockingSystem.from_api(payload)

    assert set(system.locks) == {LOCK_FRONT_DOOR, LOCK_GARAGE, LOCK_CELLAR}
    assert caplog.text.count("Skipping unsupported lock of type") == 1
    # The log names the type of the device and its properties, never their values.
    assert "PinCodeKeypad with $type, id, name, state, pins, pinCode" in caplog.text
    assert "4711" not in caplog.text
    assert "4712" not in caplog.text


@pytest.mark.parametrize(
    ("item", "type_name"),
    [
        pytest.param("text", "str", id="not_an_object"),
        pytest.param({}, "<untyped>", id="untyped"),
        pytest.param({"$type": dto("Siren")}, dto("Siren").split(",")[0], id="typed"),
    ],
)
def test_unsupported_item_type(
    item: Any, type_name: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the name given to an item the models cannot represent."""
    assert parse_api_items([item], lambda raw: raw["id"], "device") == []
    assert f"unsupported device of type {type_name} reported" in caplog.text


@pytest.mark.parametrize(
    "enum", [MobileKeyDoorStatus, MobileKeyDoorOpenAlertDelay, MobileKeySignalQuality]
)
@pytest.mark.parametrize("value", [42, None])
def test_undocumented_enum_value(
    enum: type[
        MobileKeyDoorStatus | MobileKeyDoorOpenAlertDelay | MobileKeySignalQuality
    ],
    value: int | None,
) -> None:
    """Test that a value unknown to the models does not discard the item."""
    assert enum(value).name == "UNKNOWN"
    assert not enum(value).known


def test_parent_gateway(payload: dict[str, Any]) -> None:
    """Test the lookup of a SmartBridge through its chip ID."""
    system = MobileKeyLockingSystem.from_api(payload)

    gateway = system.smart_bridge_by_chip_id("CHIP-0010")
    assert gateway is not None
    assert gateway.name == "Gateway"
    assert system.smart_bridge_by_chip_id("CHIP-9999") is None
    assert system.smart_bridge_by_chip_id(None) is None


def test_authorizations(payload: dict[str, Any]) -> None:
    """Test that only the granted authorizations of known items are kept."""
    system = MobileKeyLockingSystem.from_api(payload)

    assert [lock.id for lock in system.authorized_locks(201)] == [
        LOCK_FRONT_DOOR,
        LOCK_CELLAR,
    ]
    assert [lock.id for lock in system.authorized_locks(202)] == [LOCK_FRONT_DOOR]
    assert [medium.id for medium in system.authorized_media(LOCK_FRONT_DOOR)] == [
        201,
        202,
    ]
    assert system.authorized_media(LOCK_GARAGE) == ()


def test_validity_of_ident_media(payload: dict[str, Any]) -> None:
    """Test that the dates of another expiration type are ignored."""
    media = MobileKeyLockingSystem.from_api(payload).ident_media

    assert media[201].is_transponder
    assert media[201].valid_from is not None
    assert not media[202].is_transponder
    assert media[202].valid_from is None
    assert media[202].has_pending_task
