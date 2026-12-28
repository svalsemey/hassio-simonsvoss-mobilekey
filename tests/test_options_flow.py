"""Tests of the options flow, which also manages the guest keys."""

from http import HTTPStatus
from typing import Any

from custom_components.simonsvoss_mobilekey.config_flow import (
    CONF_AUTHORIZED_LOCKS,
    CONF_KEY,
)
from custom_components.simonsvoss_mobilekey.const import (
    ATTR_VALID_FROM,
    ATTR_VALID_TO,
    CONF_USER_AGENT,
    USER_AGENT_DEFAULT,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_LANGUAGE, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import (
    AUTH,
    KEY_CREATED,
    KEY_EXPIRED,
    KEY_GUEST,
    LOCK_FRONT_DOOR,
    LOCK_GARAGE,
    LOCK_REMOVED,
    CloudResponse,
    FakeCloud,
)

pytestmark = pytest.mark.parametrize("platforms", [[]])

NEW_KEY = {
    CONF_NAME: " Plumber ",
    CONF_EMAIL: " plumber@example.com ",
    CONF_LANGUAGE: "fr",
    ATTR_VALID_FROM: "2026-06-22 08:00:00",
    ATTR_VALID_TO: "2026-06-22 18:00:00",
    CONF_AUTHORIZED_LOCKS: [str(LOCK_FRONT_DOOR), str(LOCK_GARAGE)],
}
EDITED_KEY = {key: value for key, value in NEW_KEY.items() if key != CONF_EMAIL}


async def _async_open(
    hass: HomeAssistant, entry: MockConfigEntry, step: str
) -> ConfigFlowResult:
    """Open the options and choose an item of the menu."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _async_submit(
    hass: HomeAssistant, result: ConfigFlowResult, user_input: dict[str, Any]
) -> ConfigFlowResult:
    """Submit the current form."""
    return await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )


async def _async_edit(
    hass: HomeAssistant, entry: MockConfigEntry, key_id: int = KEY_GUEST
) -> ConfigFlowResult:
    """Open the form editing a guest key."""
    result = await _async_open(hass, entry, "edit_key")
    assert result["step_id"] == "edit_key"
    return await _async_submit(hass, result, {CONF_KEY: str(key_id)})


def _suggested(result: ConfigFlowResult) -> dict[str, Any]:
    """Return the values suggested by the current form."""
    schema = result["data_schema"]
    assert schema is not None
    return {
        str(field): get_schema_suggested_value(schema.schema, str(field))
        for field in schema.schema
    }


async def test_menu(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Test that editing is only offered when there is a key to edit."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["menu_options"] == ["settings", "create_key", "edit_key"]

    for key_id in (KEY_GUEST, KEY_EXPIRED):
        init_integration.runtime_data.async_drop_key4friends(key_id)
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["menu_options"] == ["settings", "create_key"]


async def test_settings(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Test the change of the user agent."""
    result = await _async_open(hass, init_integration, "settings")
    assert result["step_id"] == "settings"

    # A header must hold printable ASCII, and a line feed would inject another one.
    for user_agent in ("MobileKey/9\nX-Injected: 1", "Clé/9", " "):
        result = await _async_submit(hass, result, {CONF_USER_AGENT: user_agent})
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_USER_AGENT: "invalid_user_agent"}

    result = await _async_submit(hass, result, {CONF_USER_AGENT: " MobileKey/9 "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert init_integration.options == {CONF_USER_AGENT: "MobileKey/9"}
    assert init_integration.runtime_data.client.user_agent == "MobileKey/9"


async def test_unloaded_entry_only_offers_the_settings(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that the user agent can be changed when the cloud rejects it."""
    await hass.config_entries.async_unload(init_integration.entry_id)

    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["step_id"] == "settings"
    result = await _async_submit(hass, result, {CONF_USER_AGENT: USER_AGENT_DEFAULT})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_create_key(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test the creation of a key with a lock renamed for the guest."""
    result = await _async_open(hass, init_integration, "create_key")
    # From now on, for three days, in the Home Assistant time zone.
    assert _suggested(result) == {
        CONF_NAME: None,
        CONF_EMAIL: None,
        CONF_LANGUAGE: "en",
        ATTR_VALID_FROM: "2026-06-21 10:00:00",
        ATTR_VALID_TO: "2026-06-24 23:59:59",
        CONF_AUTHORIZED_LOCKS: None,
    }

    result = await _async_submit(hass, result, NEW_KEY)
    assert result["step_id"] == "guest_lock_names"
    assert _suggested(result) == {"Front door": "Front door", "Garage": "Garage"}
    assert cloud.count("CreateKey4Friends") == 0

    result = await _async_submit(hass, result, {"Front door": " Main entrance "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert init_integration.options == {}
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
    assert KEY_CREATED in init_integration.runtime_data.data.key4friends


async def test_create_key_without_lock(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test that a key opening nothing yet has no lock to rename."""
    result = await _async_open(hass, init_integration, "create_key")
    result = await _async_submit(hass, result, {**NEW_KEY, CONF_AUTHORIZED_LOCKS: []})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert cloud.commands("CreateKey4Friends")[0]["authorizations"] == []


@pytest.mark.parametrize(("language", "expected"), [("fr-CA", "fr"), ("pl", "en")])
async def test_suggested_language(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    language: str,
    expected: str,
) -> None:
    """Test that the language of the instance is suggested when supported."""
    hass.config.language = language
    result = await _async_open(hass, init_integration, "create_key")

    assert _suggested(result)[CONF_LANGUAGE] == expected


@pytest.mark.parametrize(
    ("dates", "errors"),
    [
        pytest.param(
            {ATTR_VALID_FROM: "today", ATTR_VALID_TO: "tomorrow"},
            {ATTR_VALID_FROM: "invalid_datetime", ATTR_VALID_TO: "invalid_datetime"},
            id="unparsable",
        ),
        pytest.param(
            {ATTR_VALID_TO: "tomorrow"},
            {ATTR_VALID_TO: "invalid_datetime"},
            id="unparsable_end",
        ),
        pytest.param(
            {ATTR_VALID_TO: NEW_KEY[ATTR_VALID_FROM]},
            {ATTR_VALID_TO: "invalid_validity_window"},
            id="empty",
        ),
        # The time zone given explicitly prevails over the one of the instance.
        pytest.param(
            {ATTR_VALID_TO: "2026-06-22T05:00:00+00:00"},
            {ATTR_VALID_TO: "invalid_validity_window"},
            id="inverted_in_utc",
        ),
    ],
)
@pytest.mark.parametrize("edit", [False, True])
async def test_invalid_validity(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    dates: dict[str, str],
    errors: dict[str, str],
    edit: bool,
) -> None:
    """Test that a wrong validity is reported next to its field, then corrected."""
    if edit:
        form, result = EDITED_KEY, await _async_edit(hass, init_integration)
    else:
        form = NEW_KEY
        result = await _async_open(hass, init_integration, "create_key")
    # DateTimeSelector rejects what is not a date before the flow sees it.
    flow = hass.config_entries.options._progress[result["flow_id"]]
    result = await getattr(flow, f"async_step_{result['step_id']}")({**form, **dates})
    assert result["errors"] == errors

    result = await _async_submit(hass, result, form)
    assert result["step_id"] == "guest_lock_names"


@pytest.mark.parametrize(
    ("name", "failure", "error"),
    [
        ("CreateKey4Friends", HTTPStatus.BAD_GATEWAY, "cannot_connect"),
        ("CreateKey4Friends", HTTPStatus.UNAUTHORIZED, "invalid_auth"),
    ],
)
@pytest.mark.parametrize("locks", [[], [str(LOCK_FRONT_DOOR)]])
async def test_creation_refused_by_the_cloud(
    hass: HomeAssistant,
    cloud: FakeCloud,
    init_integration: MockConfigEntry,
    name: str,
    failure: CloudResponse,
    error: str,
    locks: list[str],
) -> None:
    """Test that nothing typed is lost when the cloud fails."""
    cloud.overrides[name] = failure
    result = await _async_open(hass, init_integration, "create_key")
    user_input: dict[str, Any] = {**NEW_KEY, CONF_AUTHORIZED_LOCKS: locks}
    result = await _async_submit(hass, result, user_input)
    if locks:
        user_input = {"Front door": "Main entrance"}
        result = await _async_submit(hass, result, user_input)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert _suggested(result).items() >= user_input.items()
    assert KEY_CREATED not in init_integration.runtime_data.data.key4friends

    del cloud.overrides[name]
    result = await _async_submit(hass, result, user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert cloud.count(AUTH) <= 2


async def test_edit_key(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test that what the form does not show survives the edition."""
    result = await _async_edit(hass, init_integration)
    assert result["step_id"] == "edit_key_settings"
    assert result["description_placeholders"] == {
        "name": "Weekend guest",
        "email": "guest@example.com",
    }
    suggested = _suggested(result)
    assert suggested == {
        CONF_NAME: "Weekend guest",
        CONF_LANGUAGE: "en",
        ATTR_VALID_FROM: "2026-06-20 12:00:00",
        ATTR_VALID_TO: "2026-06-23 23:59:59",
        CONF_AUTHORIZED_LOCKS: [str(LOCK_GARAGE), str(LOCK_FRONT_DOOR)],
    }

    result = await _async_submit(hass, result, {**suggested, CONF_NAME: "Neighbor"})
    names = _suggested(result)
    assert names == {"Garage": "Garage", "Front door": "Main entrance"}
    result = await _async_submit(hass, result, {**names, "Garage": ""})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert cloud.commands("UpdateKey4Friends") == [
        {
            "key4FriendsID": KEY_GUEST,
            "name": "Neighbor",
            "language": "en",
            "expirationSettings": {
                "validFrom": "2026-06-20T12:00:00",
                "validTo": "2026-06-23T23:59:59",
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
    key = init_integration.runtime_data.data.key4friends[KEY_GUEST]
    assert key.name == "Neighbor"
    assert key.email == "guest@example.com"


async def test_edit_key_without_email_nor_known_lock(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test a key whose lock left the installation, which keeps its name."""
    result = await _async_edit(hass, init_integration, KEY_EXPIRED)
    assert result["description_placeholders"] == {"name": "Former guest", "email": "-"}

    result = await _async_submit(
        hass, result, {**EDITED_KEY, CONF_AUTHORIZED_LOCKS: [str(LOCK_REMOVED)]}
    )
    assert _suggested(result) == {"Old shed": "Old shed"}
    await _async_submit(hass, result, {})
    assert cloud.commands("UpdateKey4Friends")[0]["authorizations"] == [
        {"lockID": LOCK_REMOVED, "name": "Old shed", "notes": ""}
    ]


async def test_edit_key_without_dates_nor_lock(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test a key the cloud reports without validity, first with a failure."""
    cloud.keys[0]["expirationSettings"] = None
    await init_integration.runtime_data.async_refresh()
    cloud.overrides["UpdateKey4Friends"] = HTTPStatus.BAD_GATEWAY

    result = await _async_edit(hass, init_integration)
    suggested = _suggested(result)
    assert suggested[ATTR_VALID_FROM] is None
    assert suggested[ATTR_VALID_TO] is None

    user_input = {**EDITED_KEY, CONF_AUTHORIZED_LOCKS: []}
    result = await _async_submit(hass, result, user_input)
    assert result["errors"] == {"base": "cannot_connect"}

    del cloud.overrides["UpdateKey4Friends"]
    result = await _async_submit(hass, result, user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_locks_sharing_a_name(
    hass: HomeAssistant, cloud: FakeCloud, init_integration: MockConfigEntry
) -> None:
    """Test that homonymous locks keep a field each."""
    cloud.locks[1]["name"] = "Front door"
    await init_integration.runtime_data.async_refresh()

    result = await _async_open(hass, init_integration, "create_key")
    result = await _async_submit(hass, result, NEW_KEY)
    assert set(_suggested(result)) == {"Front door", "Front door (#102)"}

    await _async_submit(hass, result, {"Front door (#102)": "Back door"})
    assert cloud.commands("CreateKey4Friends")[0]["authorizations"] == [
        {"lockID": LOCK_FRONT_DOOR, "name": "Front door"},
        {"lockID": LOCK_GARAGE, "name": "Back door"},
    ]


async def test_key_deleted_during_its_edition(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a key deleted from MobileKey while its form is open."""
    result = await _async_edit(hass, init_integration)
    init_integration.runtime_data.async_drop_key4friends(KEY_GUEST)

    result = await _async_submit(hass, result, EDITED_KEY)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_not_found"


async def test_steps_out_of_order(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test that the lock names cannot be reviewed without a key."""
    result = await _async_open(hass, init_integration, "create_key")
    flow = hass.config_entries.options._progress[result["flow_id"]]

    result = await flow.async_step_guest_lock_names()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_not_found"


@pytest.mark.parametrize(
    "step", ["create_key", "edit_key", "edit_key_settings", "guest_lock_names"]
)
async def test_entry_unloaded_while_a_form_is_open(
    hass: HomeAssistant, init_integration: MockConfigEntry, step: str
) -> None:
    """Test that no step uses the data of an unloaded entry."""
    if step in ("create_key", "edit_key"):
        result = await _async_open(hass, init_integration, step)
        user_input = NEW_KEY if step == "create_key" else {CONF_KEY: str(KEY_GUEST)}
    else:
        result = await _async_edit(hass, init_integration)
        user_input = EDITED_KEY
        if step == "guest_lock_names":
            result = await _async_submit(hass, result, user_input)
            user_input = {}
    assert result["step_id"] == step
    await hass.config_entries.async_unload(init_integration.entry_id)

    result = await _async_submit(hass, result, user_input)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
