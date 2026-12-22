"""Diagnostics support for Matrix Audio Pool."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import MatrixAudioPoolConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MatrixAudioPoolConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a Matrix Audio Pool config entry."""
    coordinator = entry.runtime_data
    return {
        "entry": {
            "title": entry.title,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "runtime": {
            "idle_timeout_s": coordinator.idle_timeout_s,
            "reclaim_when_single": coordinator.reclaim_when_single,
            "quiet_hours_enabled": coordinator.quiet_hours_enabled,
            "quiet_hour_start": coordinator.quiet_hour_start,
            "quiet_hour_end": coordinator.quiet_hour_end,
            "standby_rooms": sorted(coordinator._standby_rooms),
            "slots": [
                {
                    "slot_id": slot.spec.slot_id,
                    "name": slot.spec.name,
                    "routing_mode": slot.spec.routing_mode,
                    "input_channel": slot.spec.input_channel,
                    "source_name": slot.spec.source_name,
                    "decoder_entity": slot.spec.decoder_entity,
                    "enabled": slot.spec.enabled,
                    "leader": slot.leader,
                    "members": list(slot.members),
                    "playback_state": str(slot.playback_state),
                    "session_seq": slot.session_seq,
                    "decoder_seen_playing": slot.decoder_seen_playing,
                }
                for slot in coordinator.slots
            ],
            "rooms": [
                {
                    "room_id": room.room_id,
                    "name": room.name,
                    "entity_id": coordinator.entity_ids_by_id.get(room.room_id),
                    "state": str(coordinator.get_room_state(room.room_id)),
                    "volume": coordinator.get_room_volume(room.room_id),
                    "muted": coordinator.get_room_muted(room.room_id),
                    "slot_id": (
                        s.spec.slot_id if (s := coordinator.slot_for_room(room.room_id)) else None
                    ),
                    "group_members": coordinator.get_group_members(room.room_id),
                    "matrix_zones": list(room.matrix_zones),
                    "avr_entity": room.avr_entity,
                }
                for room in coordinator.rooms
            ],
        },
    }
