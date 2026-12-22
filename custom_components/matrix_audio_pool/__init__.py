"""Matrix Audio Pool integration.

Implements dynamic audio stream pool allocation across N physical decoders/streamers
feeding an audio matrix, exposing one logical media_player per room with native
Home Assistant grouping (join/unjoin) for Music Assistant.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import DOMAIN
from .coordinator import MatrixAudioPoolCoordinator

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER]

type MatrixAudioPoolConfigEntry = ConfigEntry[MatrixAudioPoolCoordinator]


async def _async_cleanup_stale_entities(
    hass: HomeAssistant,
    entry: MatrixAudioPoolConfigEntry,
    valid_room_ids: set[str],
) -> None:
    """Remove entity and device registry entries for rooms deleted in options."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    valid_unique_ids = {f"{entry.entry_id}_{rid}" for rid in valid_room_ids}

    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if ent.unique_id not in valid_unique_ids:
            ent_reg.async_remove(ent.entity_id)

    for dev in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if not any(
            ident[0] == DOMAIN and ident[1] in valid_unique_ids for ident in dev.identifiers
        ):
            dev_reg.async_remove_device(dev.id)


async def async_setup_entry(hass: HomeAssistant, entry: MatrixAudioPoolConfigEntry) -> bool:
    """Set up Matrix Audio Pool from a config entry."""
    coordinator = MatrixAudioPoolCoordinator(hass, entry)
    entry.runtime_data = coordinator

    await _async_cleanup_stale_entities(
        hass, entry, {room.room_id for room in coordinator.rooms}
    )

    await coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MatrixAudioPoolConfigEntry) -> bool:
    """Unload a Matrix Audio Pool config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_stop()
    return unload_ok


async def _async_reload_entry(hass: HomeAssistant, entry: MatrixAudioPoolConfigEntry) -> None:
    """Reload config entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
