"""Tests of the config flow of the MobileKey integration."""

from http import HTTPStatus
from unittest.mock import AsyncMock, patch

from aiohttp import encode_basic_auth, hdrs
from custom_components.simonsvoss_mobilekey.const import CONF_USER_AGENT, DOMAIN
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import (
    AUTH,
    ENTRY_DATA,
    LOCKING_SYSTEM,
    PASSWORD,
    SYSTEM_NAME,
    UNIQUE_BASE,
    USERNAME,
    CloudResponse,
    FakeCloud,
)

NEW_PASSWORD = "new-password"

FAILURES = [
    pytest.param(AUTH, HTTPStatus.UNAUTHORIZED, "invalid_auth", id="invalid_auth"),
    pytest.param(AUTH, HTTPStatus.BAD_GATEWAY, "cannot_connect", id="cannot_connect"),
    pytest.param(LOCKING_SYSTEM, TimeoutError(), "cannot_connect", id="timeout"),
    pytest.param(LOCKING_SYSTEM, RuntimeError(), "unknown", id="unknown"),
]


async def test_user_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test the setup of an account, named after its locking system."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENTRY_DATA, CONF_USERNAME: f" {USERNAME} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == SYSTEM_NAME
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == UNIQUE_BASE
    assert mock_setup_entry.call_count == 1


async def test_unnamed_installation(
    hass: HomeAssistant, cloud: FakeCloud, mock_setup_entry: AsyncMock
) -> None:
    """Test that the account name stands for a missing installation name."""
    cloud.locking_system["name"] = ""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data=ENTRY_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USERNAME


@pytest.mark.parametrize(("name", "failure", "error"), FAILURES)
async def test_user_flow_recovers(
    hass: HomeAssistant,
    cloud: FakeCloud,
    mock_setup_entry: AsyncMock,
    name: str,
    failure: CloudResponse,
    error: str,
) -> None:
    """Test that the form is shown again until the account is reachable."""
    cloud.overrides[name] = failure
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data=ENTRY_DATA
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    del cloud.overrides[name]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], ENTRY_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_account_already_configured(
    hass: HomeAssistant, cloud: FakeCloud, mock_config_entry: MockConfigEntry
) -> None:
    """Test that an account is recognized whatever the case of its name."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
        data={**ENTRY_DATA, CONF_USERNAME: USERNAME.upper()},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert not cloud.requests


@pytest.mark.parametrize(("name", "failure", "error"), FAILURES)
async def test_reauthentication(
    hass: HomeAssistant,
    cloud: FakeCloud,
    mock_config_entry: MockConfigEntry,
    mock_setup_entry: AsyncMock,
    name: str,
    failure: CloudResponse,
    error: str,
) -> None:
    """Test the change of the password, first with a failure."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_USER_AGENT: "MobileKey/9"}
    )
    cloud.authorization = encode_basic_auth(USERNAME, NEW_PASSWORD)
    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == USERNAME

    cloud.overrides[name] = failure
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: NEW_PASSWORD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert mock_config_entry.data[CONF_PASSWORD] == PASSWORD

    del cloud.overrides[name]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: NEW_PASSWORD}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {**ENTRY_DATA, CONF_PASSWORD: NEW_PASSWORD}
    # The credentials are checked as they will be used, custom user agent included.
    assert cloud.requests[-1].headers[hdrs.USER_AGENT] == "MobileKey/9"


async def test_validation_session_is_released(
    hass: HomeAssistant, mock_setup_entry: AsyncMock
) -> None:
    """Test that the session opened to check the credentials is not kept."""
    with patch("aiohttp.ClientSession.detach") as mock_detach:
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}, data=ENTRY_DATA
        )
    assert mock_detach.call_count == 1
