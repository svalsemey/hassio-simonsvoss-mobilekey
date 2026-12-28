"""Coordinator fetching the locking system state from the MobileKey cloud."""

from dataclasses import replace
from datetime import timedelta
import logging
from typing import Final, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    MobileKeyApiClient,
    MobileKeyAuthenticationError,
    MobileKeyConnectionError,
    MobileKeyError,
)
from .const import CONF_USER_AGENT, DOMAIN, USER_AGENT_DEFAULT
from .models import MobileKeyKey4Friends, MobileKeyLockingSystem

_LOGGER = logging.getLogger(__name__)

# Fixed polling interval, close to the request rate of the MobileKey
# mobile application. Users needing a different cadence can disable
# polling on the config entry and trigger refreshes through the
# homeassistant.update_entity action.
_UPDATE_INTERVAL: Final = timedelta(seconds=60)

# Number of consecutive failed polls absorbed after a successful one. The
# cloud occasionally fails single requests: the last known state is kept
# meanwhile, and the entities become unavailable on the next failure.
_TOLERATED_FAILURES: Final = 2

# Device slug templates, shared by device identifiers and entity unique IDs.
SLUG_LOCK: Final = "lock_{}"
SLUG_SMARTBRIDGE: Final = "smartbridge_{}"
SLUG_IDENT_MEDIUM: Final = "identmedium_{}"
SLUG_KEY4FRIENDS: Final = "key4friends_{}"
# Device slug of the service device representing the whole installation.
SLUG_SYSTEM: Final = "system"

type MobileKeyConfigEntry = ConfigEntry[MobileKeyCoordinator]


def entry_unique_base(entry: MobileKeyConfigEntry) -> str:
    """Return the stable prefix shared by device and entity unique IDs.

    The config flow always assigns the account username as the unique
    ID of the entry; the entry ID fallback only satisfies typing.
    """
    return entry.unique_id or entry.entry_id


def entry_device_identifier(entry: MobileKeyConfigEntry, slug: str) -> tuple[str, str]:
    """Return the registry identifier of the device with the given slug."""
    return (DOMAIN, f"{entry_unique_base(entry)}_{slug}")


def device_item_id(
    entry: MobileKeyConfigEntry, slug: str, identifiers: set[tuple[str, str]]
) -> int | None:
    """Return the item ID encoded in device identifiers for the given slug.

    Device identifiers embed the numeric cloud ID of their item; the slug
    template scopes the match to one item kind and the entry prefix to
    one account. Returns None when no identifier matches.
    """
    prefix = f"{entry_unique_base(entry)}_{slug.format('')}"
    return next(
        (
            int(suffix)
            for domain, identifier in identifiers
            if domain == DOMAIN
            and (suffix := identifier.removeprefix(prefix)) != identifier
            and suffix.isdigit()
        ),
        None,
    )


def device_removed_signal(entry: MobileKeyConfigEntry) -> str:
    """Return the dispatcher signal sent when the user removes a device."""
    return f"{DOMAIN}_{entry.entry_id}_device_removed"


def entry_user_agent(entry: MobileKeyConfigEntry) -> str:
    """Return the cloud User-Agent header configured for the entry."""
    user_agent: str = entry.options.get(CONF_USER_AGENT, USER_AGENT_DEFAULT)
    return user_agent


class MobileKeyCoordinator(DataUpdateCoordinator[MobileKeyLockingSystem]):
    """Poll the full locking system state for one MobileKey account."""

    config_entry: MobileKeyConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MobileKeyConfigEntry,
        client: MobileKeyApiClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=_UPDATE_INTERVAL,
        )
        self.client = client
        # Failures still tolerated: none until a first poll succeeds, so
        # an unreachable cloud fails the setup right away.
        self._tolerated_failures = 0
        # The health listener lets the API health binary sensor react to
        # failed commands immediately instead of waiting for the next poll.
        client.set_health_listener(self.async_update_listeners)

    @property
    def unique_base(self) -> str:
        """Return the stable prefix shared by device and entity unique IDs."""
        return entry_unique_base(self.config_entry)

    def device_identifier(self, slug: str) -> tuple[str, str]:
        """Return the registry identifier of the device with the given slug."""
        return entry_device_identifier(self.config_entry, slug)

    @callback
    def apply_options(self) -> None:
        """Apply the entry options to the API client.

        A new user agent applies from the next request, the session being
        renewed automatically if the cloud rejects it.
        """
        self.client.user_agent = entry_user_agent(self.config_entry)

    @callback
    def async_upsert_key4friends(self, key: MobileKeyKey4Friends) -> None:
        """Merge a freshly created or edited key into the coordinator data.

        Updating the data immediately materializes the registry device
        and entities of the key without waiting for the next poll.
        """
        self.async_set_updated_data(
            replace(
                self.data,
                key4friends={**self.data.key4friends, key.id: key},
                version=self.client.version or self.data.version,
            )
        )

    @callback
    def async_drop_key4friends(self, key_id: int) -> None:
        """Drop a deleted key from the coordinator data.

        Updating the data immediately releases the entities of the key,
        so its registry device is not resurrected before the next poll.
        """
        self.async_set_updated_data(
            replace(
                self.data,
                key4friends={
                    item_id: item
                    for item_id, item in self.data.key4friends.items()
                    if item_id != key_id
                },
                version=self.client.version or self.data.version,
            )
        )

    async def async_delete_key4friends(self, key: MobileKeyKey4Friends) -> None:
        """Delete a Key4Friends key from the cloud, then from the local data.

        The cloud deletion must succeed before the local state changes,
        so a failure leaves both sides consistent. The guest is notified
        of the deletion by the cloud.
        """
        try:
            await self.client.async_delete_key4friends(key.id)
        except MobileKeyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="key4friends_delete_failed",
                translation_placeholders={"name": key.name},
            ) from err
        self.async_drop_key4friends(key.id)

    @override
    async def _async_update_data(self) -> MobileKeyLockingSystem:
        """Fetch the current locking system state from the cloud.

        Key4Friends keys are listed after the locking system state, whose
        version the request echoes and whose locks the returned
        authorizations reference. The reported data version is the most
        recent one seen across both calls.
        Isolated communication failures keep the current state; rejected
        credentials never do, as only the user can solve them.
        """
        try:
            system = await self.client.async_get_locking_system()
            keys = await self.client.async_list_key4friends()
        except MobileKeyAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
                translation_placeholders={
                    "username": self.config_entry.data[CONF_USERNAME]
                },
            ) from err
        except MobileKeyConnectionError as err:
            if self._tolerated_failures > 0:
                self._tolerated_failures -= 1
                _LOGGER.debug("Keeping the last known state: %s", err)
                return self.data
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        self._tolerated_failures = _TOLERATED_FAILURES
        system = replace(
            system,
            key4friends={key.id: key for key in keys},
            version=self.client.version or system.version,
        )
        self._async_prune_stale_devices(system)
        return system

    @callback
    def _async_prune_stale_devices(self, system: MobileKeyLockingSystem) -> None:
        """Remove registry devices no longer reported by the locking system.

        The cloud always returns the full installation, so any registered
        device missing from the payload has been deleted; removing it also
        cascades the removal of its entities. The service device standing
        for the installation itself is always kept.
        """
        identifiers = {
            self.device_identifier(SLUG_SYSTEM),
            *(
                self.device_identifier(slug.format(item_id))
                for slug, item_ids in (
                    (SLUG_LOCK, system.locks),
                    (SLUG_SMARTBRIDGE, system.smart_bridges),
                    (SLUG_IDENT_MEDIUM, system.ident_media),
                    (SLUG_KEY4FRIENDS, system.key4friends),
                )
                for item_id in item_ids
            ),
        }
        device_registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            if device.identifiers.isdisjoint(identifiers):
                device_registry.async_remove_device(device.id)
