"""MediaPlayer entities for Matrix Audio Pool."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MatrixAudioPoolConfigEntry
from .const import DOMAIN, RoomSpec
from .coordinator import MatrixAudioPoolCoordinator

SUPPORTED_FEATURES = (
    MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.GROUPING
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MatrixAudioPoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matrix Audio Pool room media_player entities."""
    coordinator = entry.runtime_data
    async_add_entities(
        MatrixRoomMediaPlayer(coordinator, entry.entry_id, room) for room in coordinator.rooms
    )


class MatrixRoomMediaPlayer(MediaPlayerEntity):
    """Logical room player backed by a dynamically leased stream & audio matrix."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = SUPPORTED_FEATURES

    def __init__(
        self,
        coordinator: MatrixAudioPoolCoordinator,
        entry_id: str,
        spec: RoomSpec,
    ) -> None:
        self.coordinator = coordinator
        self.spec = spec
        self._attr_unique_id = f"{entry_id}_{spec.room_id}"
        self._attr_suggested_object_id = spec.room_id
        self._attr_name = spec.name
        self._attr_icon = spec.icon
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_{spec.room_id}")},
            name=spec.name,
            manufacturer="Matrix Audio Pool",
            model="Dynamic Matrix Room",
        )
        self._unsub: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.coordinator.register_entity(self.spec.room_id, self.entity_id)
        self._unsub = self.coordinator.add_listener(self.spec.room_id, self._handle_update)
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def state(self) -> MediaPlayerState:
        return self.coordinator.get_room_state(self.spec.room_id)

    @property
    def volume_level(self) -> float | None:
        return self.coordinator.get_room_volume(self.spec.room_id)

    @property
    def is_volume_muted(self) -> bool | None:
        return self.coordinator.get_room_muted(self.spec.room_id)

    @property
    def group_members(self) -> list[str] | None:
        return self.coordinator.get_group_members(self.spec.room_id)

    @property
    def media_content_id(self) -> str | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_content_id if slot is not None else None

    @property
    def media_content_type(self) -> str | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_content_type if slot is not None else None

    @property
    def media_title(self) -> str | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_title if slot is not None else None

    @property
    def media_artist(self) -> str | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_artist if slot is not None else None

    @property
    def media_album_name(self) -> str | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_album_name if slot is not None else None

    @property
    def media_duration(self) -> int | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return (
            int(slot.media_duration)
            if slot is not None and slot.media_duration is not None
            else None
        )

    @property
    def media_image_url(self) -> str | None:
        """Expose artwork via media_image_url so Home Assistant proxies it safely."""
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_image_url if slot is not None else None

    @property
    def media_position(self) -> int | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return (
            int(slot.media_position)
            if slot is not None and slot.media_position is not None
            else None
        )

    @property
    def media_position_updated_at(self) -> datetime | None:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        return slot.media_position_updated_at if slot is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        slot = self.coordinator.slot_for_room(self.spec.room_id)
        leader_eid = (
            self.coordinator.entity_ids_by_id.get(slot.leader)
            if slot is not None and slot.leader is not None
            else None
        )
        return {
            "pool_slot_id": slot.spec.slot_id if slot is not None else None,
            "pool_slot_name": slot.spec.name if slot is not None else None,
            "matrix_input": slot.spec.input_channel if slot is not None else None,
            "matrix_source": slot.spec.source_name if slot is not None else None,
            "matrix_decoder": slot.spec.decoder_entity if slot is not None else None,
            "matrix_leader": leader_eid,
            "matrix_zones": list(self.spec.matrix_zones),
            "avr_entity": self.spec.avr_entity,
            "pool_active_slots": [s.spec.slot_id for s in self.coordinator.slots],
            "max_volume": self.spec.max_vol,
        }

    async def async_play_media(self, media_type: str, media_id: str, **kwargs: Any) -> None:
        await self.coordinator.async_play_media(
            self.spec.room_id, media_type, media_id, kwargs.get("extra")
        )

    async def async_media_play(self) -> None:
        await self.coordinator.async_media_play(self.spec.room_id)

    async def async_media_pause(self) -> None:
        await self.coordinator.async_media_pause(self.spec.room_id)

    async def async_media_stop(self) -> None:
        await self.coordinator.async_media_stop(self.spec.room_id)

    async def async_turn_on(self) -> None:
        await self.coordinator.async_turn_on(self.spec.room_id)

    async def async_turn_off(self) -> None:
        await self.coordinator.async_turn_off(self.spec.room_id)

    async def async_set_volume_level(self, volume: float) -> None:
        await self.coordinator.async_set_volume_level(self.spec.room_id, volume)

    async def async_mute_volume(self, mute: bool) -> None:
        await self.coordinator.async_mute_volume(self.spec.room_id, mute)

    async def async_join_players(self, group_members: list[str]) -> None:
        await self.coordinator.async_join(self.spec.room_id, group_members)

    async def async_unjoin_player(self) -> None:
        await self.coordinator.async_unjoin(self.spec.room_id)
