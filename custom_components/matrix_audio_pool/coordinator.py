"""Dynamic stream pool coordinator for Matrix Audio Pool."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import logging
import time
from typing import Any

from homeassistant.components.media_player import MediaPlayerState
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import (
    AVR_EXTERNAL_LEAVE_DEBOUNCE_S,
    CONF_IDLE_TIMEOUT,
    CONF_QUIET_HOUR_END,
    CONF_QUIET_HOUR_START,
    CONF_QUIET_HOURS_ENABLED,
    CONF_RECLAIM_WHEN_SINGLE,
    CONF_ROOMS,
    CONF_SLOTS,
    DECODER_START_GRACE_S,
    DEFAULT_IDLE_TIMEOUT_MINUTES,
    DEFAULT_QUIET_HOUR_END,
    DEFAULT_QUIET_HOUR_START,
    DEFAULT_QUIET_HOURS_ENABLED,
    DEFAULT_RECLAIM_WHEN_SINGLE,
    OFF_STATES,
    OPTIMISTIC_HOLD_S,
    ROUTING_TRIAD_AMS,
    STANDBY_MAX_TIMEOUT_S,
    UNAVAILABLE_STATES,
    PoolSlotSpec,
    RoomSpec,
)

_LOGGER = logging.getLogger(__name__)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val) if val is not None else default
    except (ValueError, TypeError):
        return default


@dataclass
class StreamSlot:
    """Mutable runtime state for one physical decoder -> matrix input."""

    spec: PoolSlotSpec
    members: list[str] = field(default_factory=list)
    playback_state: MediaPlayerState = MediaPlayerState.IDLE
    media_content_id: str | None = None
    media_content_type: str | None = None
    media_title: str | None = None
    media_artist: str | None = None
    media_album_name: str | None = None
    media_duration: float | None = None
    media_image_url: str | None = None
    media_position: float | None = None
    media_position_updated_at: datetime | None = None
    start_grace_until: float = 0.0
    decoder_seen_playing: bool = False
    last_activity: float = field(default_factory=time.monotonic)
    idle_timer: asyncio.TimerHandle | None = None
    grace_timer: asyncio.TimerHandle | None = None
    session_seq: int = 0

    @property
    def is_free(self) -> bool:
        return len(self.members) == 0

    @property
    def leader(self) -> str | None:
        return self.members[0] if self.members else None

    def clear_media(self) -> None:
        self.playback_state = MediaPlayerState.IDLE
        self.media_content_id = None
        self.media_content_type = None
        self.media_title = None
        self.media_artist = None
        self.media_album_name = None
        self.media_duration = None
        self.media_image_url = None
        self.media_position = None
        self.media_position_updated_at = None
        self.decoder_seen_playing = False
        self.start_grace_until = 0.0


class MatrixAudioPoolCoordinator:
    """Coordinates dynamic leasing of physical decoders across audio matrix rooms.

    Two-level deadlock-free locking discipline:
    - ``self._lock`` protects ONLY fast in-memory slot/membership mutations
      (never held across hardware I/O or sleeps).
    - ``self._room_locks[room_id]`` serializes slow hardware operations
      (matrix routing, external AVR wake, volume, mute) per individual room so
      waking a slow AVR never blocks any other room.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._lock = asyncio.Lock()

        cfg: dict[str, Any] = {**entry.data, **entry.options}
        self.idle_timeout_s = max(
            0.05, float(cfg.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT_MINUTES)) * 60.0
        )
        self.reclaim_when_single = bool(
            cfg.get(CONF_RECLAIM_WHEN_SINGLE, DEFAULT_RECLAIM_WHEN_SINGLE)
        )
        self.quiet_hours_enabled = bool(
            cfg.get(CONF_QUIET_HOURS_ENABLED, DEFAULT_QUIET_HOURS_ENABLED)
        )
        self.quiet_hour_start = int(cfg.get(CONF_QUIET_HOUR_START, DEFAULT_QUIET_HOUR_START)) % 24
        self.quiet_hour_end = int(cfg.get(CONF_QUIET_HOUR_END, DEFAULT_QUIET_HOUR_END)) % 24

        self.all_slot_specs: list[PoolSlotSpec] = [
            PoolSlotSpec.from_dict(s) for s in cfg.get(CONF_SLOTS, []) if isinstance(s, dict)
        ]
        self.slots: list[StreamSlot] = [StreamSlot(spec=s) for s in self.all_slot_specs if s.enabled]
        self.slots_by_decoder: dict[str, StreamSlot] = {
            s.spec.decoder_entity: s for s in self.slots
        }

        self.rooms: list[RoomSpec] = [
            RoomSpec.from_dict(r) for r in cfg.get(CONF_ROOMS, []) if isinstance(r, dict)
        ]
        self.rooms_by_id: dict[str, RoomSpec] = {r.room_id: r for r in self.rooms}
        self._room_locks: dict[str, asyncio.Lock] = {r.room_id: asyncio.Lock() for r in self.rooms}

        self._rooms_by_hw: dict[str, list[str]] = {}
        self._rooms_by_avr: dict[str, list[str]] = {}
        for room in self.rooms:
            for zone in room.matrix_zones:
                self._rooms_by_hw.setdefault(zone, []).append(room.room_id)
            if room.avr_entity:
                self._rooms_by_avr.setdefault(room.avr_entity, []).append(room.room_id)

        self.entity_ids_by_id: dict[str, str] = {}
        self.ids_by_entity_id: dict[str, str] = {}

        self._last_volume: dict[str, float] = {r.room_id: r.wake_vol_day for r in self.rooms}
        self._last_muted: dict[str, bool] = {r.room_id: False for r in self.rooms}
        self._opt_vol_until: dict[str, float] = {r.room_id: 0.0 for r in self.rooms}
        self._opt_mute_until: dict[str, float] = {r.room_id: 0.0 for r in self.rooms}
        self._standby_rooms: set[str] = set()
        self._standby_timers: dict[str, asyncio.TimerHandle] = {}

        self._listeners: dict[str, list[Callable[[], None]]] = {}
        self._unsubs: list[Callable[[], None]] = []

        self._avr_waking_until: dict[str, float] = {r.room_id: 0.0 for r in self.rooms}
        self._avr_leave_timers: dict[str, asyncio.TimerHandle] = {}
        self._avr_post_wake_timers: dict[str, asyncio.TimerHandle] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Any) -> None:
        task = self.hass.async_create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def register_entity(self, room_id: str, entity_id: str) -> None:
        self.entity_ids_by_id[room_id] = entity_id
        self.ids_by_entity_id[entity_id] = room_id

    def add_listener(self, room_id: str, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.setdefault(room_id, []).append(cb)

        @callback
        def _unsub() -> None:
            cbs = self._listeners.get(room_id)
            if cbs and cb in cbs:
                cbs.remove(cb)

        return _unsub

    @callback
    def _notify_rooms(self, room_ids: list[str] | set[str]) -> None:
        for rid in room_ids:
            for cb in list(self._listeners.get(rid, ())):
                cb()

    @callback
    def _notify_all(self) -> None:
        for cbs in list(self._listeners.values()):
            for cb in list(cbs):
                cb()

    async def async_start(self) -> None:
        decoders = [s.spec.decoder_entity for s in self.slots]
        matrix_entities = sorted(self._rooms_by_hw.keys())
        avr_entities = sorted(self._rooms_by_avr.keys())

        if decoders:
            self._unsubs.append(
                async_track_state_change_event(self.hass, decoders, self._handle_decoder_event)
            )
        if matrix_entities:
            self._unsubs.append(
                async_track_state_change_event(self.hass, matrix_entities, self._handle_hw_event)
            )
        if avr_entities:
            self._unsubs.append(
                async_track_state_change_event(self.hass, avr_entities, self._handle_avr_event)
            )
        self._seed_volumes()
        self._reconcile_from_hardware()

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

        for slot in self.slots:
            self._cancel_idle_timer(slot)
            self._cancel_grace_timer(slot)

        for timer in self._standby_timers.values():
            timer.cancel()
        self._standby_timers.clear()
        self._standby_rooms.clear()

        for timer in self._avr_leave_timers.values():
            timer.cancel()
        self._avr_leave_timers.clear()

        for timer in self._avr_post_wake_timers.values():
            timer.cancel()
        self._avr_post_wake_timers.clear()

        for task in list(self._background_tasks):
            task.cancel()
        self._background_tasks.clear()

    def _seed_volumes(self) -> None:
        for room in self.rooms:
            if room.has_avr and room.avr_entity:
                ent = room.avr_entity
            elif room.matrix_zones:
                ent = room.matrix_zones[0]
            else:
                continue

            st = self.hass.states.get(ent)
            if st is None or st.state in OFF_STATES:
                continue
            if room.has_avr and room.avr_source and st.attributes.get("source") != room.avr_source:
                continue
            vol = st.attributes.get("volume_level")
            if isinstance(vol, (int, float)):
                self._last_volume[room.room_id] = min(room.max_vol, max(0.0, float(vol)))
            muted = st.attributes.get("is_volume_muted")
            if isinstance(muted, bool):
                self._last_muted[room.room_id] = muted

    def _reconcile_from_hardware(self) -> None:
        """Re-attach rooms already routed on hardware after a Home Assistant restart."""
        assigned_rooms: set[str] = set()
        for slot in self.slots:
            matched: list[str] = []
            for room in self.rooms:
                if room.room_id in assigned_rooms:
                    continue
                if room.has_avr and room.avr_entity:
                    if self._is_avr_busy_elsewhere(room):
                        continue
                    avr_st = self.hass.states.get(room.avr_entity)
                    if avr_st is None or avr_st.state in OFF_STATES:
                        continue
                    if room.avr_source and avr_st.attributes.get("source") != room.avr_source:
                        continue

                zone_matched = any(
                    (zst := self.hass.states.get(zone)) is not None
                    and zst.state not in OFF_STATES
                    and self._zone_matches_slot(zst, slot.spec)
                    for zone in room.matrix_zones
                )
                if zone_matched:
                    matched.append(room.room_id)
                    assigned_rooms.add(room.room_id)

            if not matched:
                continue

            slot.members = matched
            slot.session_seq += 1
            slot.last_activity = time.monotonic()

            dec_st = self.hass.states.get(slot.spec.decoder_entity)
            dec_state = dec_st.state if dec_st is not None else MediaPlayerState.IDLE
            if dec_state == MediaPlayerState.PLAYING:
                slot.playback_state = MediaPlayerState.PLAYING
                slot.decoder_seen_playing = True
                self._cancel_idle_timer(slot)
            elif dec_state == MediaPlayerState.PAUSED:
                slot.playback_state = MediaPlayerState.PAUSED
                self._arm_idle_timer(slot, force=True)
            else:
                slot.playback_state = MediaPlayerState.IDLE
                self._arm_idle_timer(slot, force=True)

            if dec_st is not None and dec_state in (
                MediaPlayerState.PLAYING,
                MediaPlayerState.PAUSED,
            ):
                attrs = dec_st.attributes
                slot.media_title = attrs.get("media_title")
                slot.media_artist = attrs.get("media_artist")
                slot.media_album_name = attrs.get("media_album_name")
                dur = attrs.get("media_duration")
                slot.media_duration = float(dur) if isinstance(dur, (int, float)) else None
                slot.media_image_url = attrs.get("media_image_url") or attrs.get("entity_picture")
                pos = attrs.get("media_position")
                if isinstance(pos, (int, float)):
                    slot.media_position = float(pos)
                    pos_at = attrs.get("media_position_updated_at")
                    if isinstance(pos_at, datetime):
                        slot.media_position_updated_at = pos_at
                    elif isinstance(pos_at, str):
                        slot.media_position_updated_at = dt_util.parse_datetime(pos_at)

            _LOGGER.info(
                "Reconciled matrix slot %s from hardware (rooms=%s, state=%s)",
                slot.spec.slot_id,
                slot.members,
                slot.playback_state,
            )

    def _is_quiet_hours(self) -> bool:
        if not self.quiet_hours_enabled:
            return False
        start = self.quiet_hour_start
        end = self.quiet_hour_end
        if start == end:
            return False
        hour = dt_util.now().hour
        if start > end:
            # Wrap-around window (e.g., 22..7)
            return hour >= start or hour < end
        # Same-day window (e.g., 1..6)
        return start <= hour < end

    def _wake_volume_for(self, room: RoomSpec) -> float:
        return room.wake_vol_night if self._is_quiet_hours() else room.wake_vol_day

    def _is_avr_busy_elsewhere(self, room: RoomSpec) -> bool:
        if not room.avr_entity:
            return False
        st = self.hass.states.get(room.avr_entity)
        if st is None or st.state in OFF_STATES:
            return False
        if room.avr_source:
            return st.attributes.get("source") != room.avr_source
        return False

    def _is_decoder_available(self, decoder_entity: str) -> bool:
        st = self.hass.states.get(decoder_entity)
        return st is not None and st.state not in UNAVAILABLE_STATES

    @staticmethod
    def _zone_matches_slot(state: Any, spec: PoolSlotSpec) -> bool:
        if spec.input_channel is not None and state.attributes.get("input_channel") is not None:
            return _safe_int(state.attributes.get("input_channel"), -1) == spec.input_channel
        if spec.source_name:
            return state.attributes.get("source") == spec.source_name
        return False

    def slot_for_room(self, room_id: str) -> StreamSlot | None:
        for slot in self.slots:
            if room_id in slot.members:
                return slot
        return None

    def get_room_state(self, room_id: str) -> MediaPlayerState:
        slot = self.slot_for_room(room_id)
        if slot is not None:
            return slot.playback_state
        return MediaPlayerState.IDLE if room_id in self._standby_rooms else MediaPlayerState.OFF

    def _clear_standby(self, room_id: str) -> None:
        self._standby_rooms.discard(room_id)
        timer = self._standby_timers.pop(room_id, None)
        if timer is not None:
            timer.cancel()

    def _set_standby(self, room_id: str) -> None:
        self._clear_standby(room_id)
        self._standby_rooms.add(room_id)

        @callback
        def _expire() -> None:
            self._standby_timers.pop(room_id, None)
            if room_id in self._standby_rooms:
                self._standby_rooms.discard(room_id)
                self._notify_rooms([room_id])

        self._standby_timers[room_id] = self.hass.loop.call_later(
            min(STANDBY_MAX_TIMEOUT_S, self.idle_timeout_s), _expire
        )

    def get_room_volume(self, room_id: str) -> float:
        """Return clamped hardware volume, honoring brief optimistic hold after writes."""
        if time.monotonic() < self._opt_vol_until[room_id]:
            return self._last_volume[room_id]
        room = self.rooms_by_id[room_id]
        if room.has_avr and room.avr_entity:
            st = self.hass.states.get(room.avr_entity)
            if (
                st is not None
                and st.state not in OFF_STATES
                and (not room.avr_source or st.attributes.get("source") == room.avr_source)
            ):
                vol = st.attributes.get("volume_level")
                if isinstance(vol, (int, float)):
                    self._last_volume[room_id] = min(room.max_vol, max(0.0, float(vol)))
            return self._last_volume[room_id]

        vols = []
        for zone in room.matrix_zones:
            st = self.hass.states.get(zone)
            if st is not None and st.state not in OFF_STATES:
                v = st.attributes.get("volume_level")
                if isinstance(v, (int, float)):
                    vols.append(float(v))
        if vols:
            self._last_volume[room_id] = min(room.max_vol, max(0.0, sum(vols) / len(vols)))
        return self._last_volume[room_id]

    def get_room_muted(self, room_id: str) -> bool:
        """Return mute state, honoring brief optimistic hold so stale twin reads never clobber."""
        if time.monotonic() < self._opt_mute_until[room_id]:
            return self._last_muted[room_id]
        room = self.rooms_by_id[room_id]
        if room.has_avr and room.avr_entity:
            st = self.hass.states.get(room.avr_entity)
            if (
                st is not None
                and st.state not in OFF_STATES
                and (not room.avr_source or st.attributes.get("source") == room.avr_source)
            ):
                m = st.attributes.get("is_volume_muted")
                if isinstance(m, bool):
                    self._last_muted[room_id] = m
            return self._last_muted[room_id]

        mutes = []
        for zone in room.matrix_zones:
            st = self.hass.states.get(zone)
            if st is not None and st.state not in OFF_STATES:
                m = st.attributes.get("is_volume_muted")
                if isinstance(m, bool):
                    mutes.append(m)
        if mutes:
            self._last_muted[room_id] = all(mutes)
        return self._last_muted[room_id]

    def get_group_members(self, room_id: str) -> list[str] | None:
        slot = self.slot_for_room(room_id)
        if slot is None or len(slot.members) <= 1:
            return None
        return [self.entity_ids_by_id[rid] for rid in slot.members if rid in self.entity_ids_by_id]

    # ---- Timers (idle release & decoder startup grace reconciliation) ----

    def _cancel_idle_timer(self, slot: StreamSlot) -> None:
        if slot.idle_timer is not None:
            slot.idle_timer.cancel()
            slot.idle_timer = None

    def _cancel_grace_timer(self, slot: StreamSlot) -> None:
        if slot.grace_timer is not None:
            slot.grace_timer.cancel()
            slot.grace_timer = None

    def _arm_idle_timer(self, slot: StreamSlot, *, force: bool = False) -> None:
        if slot.is_free or slot.playback_state == MediaPlayerState.PLAYING:
            self._cancel_idle_timer(slot)
            return
        if slot.idle_timer is not None and not force:
            return  # Do not reset timer on unrelated attribute-only updates
        self._cancel_idle_timer(slot)
        expected_seq = slot.session_seq

        @callback
        def _on_timeout() -> None:
            slot.idle_timer = None
            self._spawn(self._async_release_if_idle(slot, expected_seq))

        slot.idle_timer = self.hass.loop.call_later(self.idle_timeout_s, _on_timeout)

    def _arm_grace_window(self, slot: StreamSlot) -> None:
        """Start/refresh decoder startup grace with expiry reconciliation."""
        self._cancel_grace_timer(slot)
        slot.decoder_seen_playing = False
        slot.start_grace_until = time.monotonic() + DECODER_START_GRACE_S
        expected_seq = slot.session_seq

        @callback
        def _on_grace_expired() -> None:
            slot.grace_timer = None
            if slot.session_seq != expected_seq or slot.is_free or slot.decoder_seen_playing:
                return
            st = self.hass.states.get(slot.spec.decoder_entity)
            dec_state = st.state if st is not None else MediaPlayerState.IDLE
            if dec_state == MediaPlayerState.PLAYING:
                slot.decoder_seen_playing = True
                return
            slot.playback_state = (
                MediaPlayerState.PAUSED
                if dec_state == MediaPlayerState.PAUSED
                else MediaPlayerState.IDLE
            )
            slot.last_activity = time.monotonic()
            self._arm_idle_timer(slot, force=True)
            self._notify_rooms(list(slot.members))

        slot.grace_timer = self.hass.loop.call_later(DECODER_START_GRACE_S + 0.5, _on_grace_expired)

    async def _async_release_if_idle(self, slot: StreamSlot, expected_seq: int) -> None:
        async with self._lock:
            if (
                slot.session_seq != expected_seq
                or slot.is_free
                or slot.playback_state == MediaPlayerState.PLAYING
            ):
                return
            _LOGGER.info(
                "Releasing idle matrix slot %s (rooms=%s)", slot.spec.slot_id, slot.members
            )
            members, stop_target = self._detach_slot_state_locked(slot)
        await self._teardown_hw(members, stop_target)
        self._notify_rooms(members)

    # ---- State change listeners ----

    @callback
    def _handle_decoder_event(self, event: Event[Any]) -> None:
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        if not entity_id or new_state is None:
            return
        slot = self.slots_by_decoder.get(entity_id)
        if slot is None or slot.is_free:
            return

        now_mono = time.monotonic()
        st = new_state.state
        prev_pb = slot.playback_state

        if st == MediaPlayerState.PLAYING:
            slot.decoder_seen_playing = True
            self._cancel_grace_timer(slot)
            slot.playback_state = MediaPlayerState.PLAYING
            slot.last_activity = now_mono
            self._cancel_idle_timer(slot)
        elif st == MediaPlayerState.PAUSED:
            if slot.decoder_seen_playing or now_mono >= slot.start_grace_until:
                slot.playback_state = MediaPlayerState.PAUSED
                if prev_pb != MediaPlayerState.PAUSED:
                    slot.last_activity = now_mono
                    self._arm_idle_timer(slot, force=True)
                else:
                    self._arm_idle_timer(slot)
        elif (
            st in (MediaPlayerState.IDLE, MediaPlayerState.OFF) or st in UNAVAILABLE_STATES
        ) and (slot.decoder_seen_playing or now_mono >= slot.start_grace_until):
            slot.playback_state = MediaPlayerState.IDLE
            if prev_pb != MediaPlayerState.IDLE:
                slot.last_activity = now_mono
                self._arm_idle_timer(slot, force=True)
            else:
                self._arm_idle_timer(slot)

        pos = new_state.attributes.get("media_position")
        if isinstance(pos, (int, float)):
            slot.media_position = float(pos)
            pos_at = new_state.attributes.get("media_position_updated_at")
            if isinstance(pos_at, datetime):
                slot.media_position_updated_at = pos_at
            elif isinstance(pos_at, str):
                slot.media_position_updated_at = dt_util.parse_datetime(pos_at)

        self._notify_rooms(list(slot.members))

    @callback
    def _handle_hw_event(self, event: Event[Any]) -> None:
        entity_id = event.data.get("entity_id")
        if entity_id and entity_id in self._rooms_by_hw:
            self._notify_rooms(self._rooms_by_hw[entity_id])

    def _schedule_avr_post_wake_check(self, room_id: str, delay_s: float) -> None:
        existing = self._avr_post_wake_timers.pop(room_id, None)
        if existing is not None:
            existing.cancel()

        @callback
        def _check() -> None:
            self._avr_post_wake_timers.pop(room_id, None)
            self._spawn(self._async_handle_avr_left(room_id))

        self._avr_post_wake_timers[room_id] = self.hass.loop.call_later(delay_s, _check)

    @callback
    def _handle_avr_event(self, event: Event[Any]) -> None:
        entity_id = event.data.get("entity_id")
        new_state = event.data.get("new_state")
        if not entity_id or new_state is None or new_state.state in UNAVAILABLE_STATES:
            return

        room_ids = self._rooms_by_avr.get(entity_id, ())
        for room_id in room_ids:
            room = self.rooms_by_id[room_id]
            if self.slot_for_room(room_id) is not None:
                left_music = new_state.state == MediaPlayerState.OFF or (
                    bool(room.avr_source) and new_state.attributes.get("source") != room.avr_source
                )
                now_mono = time.monotonic()
                waking_until = self._avr_waking_until.get(room_id, 0.0)
                if now_mono < waking_until:
                    if left_music:
                        # Never drop an external leave inside the wake window — re-verify right after
                        self._schedule_avr_post_wake_check(room_id, (waking_until - now_mono) + 1.0)
                elif left_music:
                    if room_id not in self._avr_leave_timers:

                        @callback
                        def _on_left(rid: str = room_id) -> None:
                            self._avr_leave_timers.pop(rid, None)
                            self._spawn(self._async_handle_avr_left(rid))

                        self._avr_leave_timers[room_id] = self.hass.loop.call_later(
                            AVR_EXTERNAL_LEAVE_DEBOUNCE_S, _on_left
                        )
                else:
                    pending = self._avr_leave_timers.pop(room_id, None)
                    if pending is not None:
                        pending.cancel()
            self._notify_rooms([room_id])

    async def _async_handle_avr_left(self, room_id: str) -> None:
        room = self.rooms_by_id.get(room_id)
        if room is None or not room.avr_entity:
            return
        if time.monotonic() < self._avr_waking_until.get(room_id, 0.0):
            return
        st = self.hass.states.get(room.avr_entity)
        if st is None or st.state in UNAVAILABLE_STATES:
            return
        if st.state != MediaPlayerState.OFF and (
            not room.avr_source or st.attributes.get("source") == room.avr_source
        ):
            return

        async with self._lock:
            slot = self.slot_for_room(room_id)
            if slot is None:
                return
            _LOGGER.info(
                "External AVR %s left music source or turned off; detaching room %s",
                room.avr_entity,
                room_id,
            )
            affected = list(slot.members)
            stop_target = self._detach_room_state_locked(room_id)
        await self._disconnect_room_hw(room, power_off_avr=False)
        if stop_target is not None:
            await self._stop_decoder_if_seq(*stop_target)
        self._notify_rooms(affected)

    # ---- Per-room hardware operations (NEVER called while holding self._lock!) ----

    async def _route_zones_hw(
        self, zones: list[str], spec: PoolSlotSpec, *, turn_on: bool
    ) -> None:
        if not zones:
            return
        if spec.routing_mode == ROUTING_TRIAD_AMS:
            await self._safe_call(
                "triad_ams",
                "turn_on_with_source",
                {"entity_id": zones, "input_entity_id": spec.decoder_entity},
            )
            return

        if turn_on:
            await self._safe_call("media_player", "turn_on", {"entity_id": zones})
        if spec.source_name:
            await self._safe_call(
                "media_player",
                "select_source",
                {"entity_id": zones, "source": spec.source_name},
            )

    async def _route_room_hw(self, room: RoomSpec, spec: PoolSlotSpec) -> None:
        """Route all physical outputs of room to spec under per-room lock."""
        async with self._room_locks[room.room_id]:
            cur_slot = self.slot_for_room(room.room_id)
            if cur_slot is None or cur_slot.spec.slot_id != spec.slot_id:
                return  # Stale route superseded by turn_off or newer lease
            if room.has_avr:
                await self._wake_avr_and_route_hw(room, spec)
                return

            wake_vol = self._wake_volume_for(room)
            cap_vol = (
                min(0.30, room.max_vol) if self._is_quiet_hours() else min(0.55, room.max_vol)
            )

            # Inspect each zone individually so a half-off twin/multi-zone room
            # safely mutes and stages wake_vol on only the off zone(s) before routing.
            off_zones: list[str] = []
            switch_zones: list[str] = []
            already_zones: list[str] = []

            for zone in room.matrix_zones:
                st = self.hass.states.get(zone)
                if st is None or st.state in OFF_STATES:
                    off_zones.append(zone)
                elif self._zone_matches_slot(st, spec):
                    already_zones.append(zone)
                else:
                    switch_zones.append(zone)

            for zone in already_zones:
                st = self.hass.states.get(zone)
                cur = float(st.attributes.get("volume_level") or 0.0) if st else 0.0
                if cur > room.max_vol:
                    await self._safe_call(
                        "media_player",
                        "volume_set",
                        {"entity_id": zone, "volume_level": room.max_vol},
                    )
                    self._last_volume[room.room_id] = room.max_vol
                    self._opt_vol_until[room.room_id] = time.monotonic() + OPTIMISTIC_HOLD_S

            if off_zones:
                target_vol = wake_vol
                if already_zones:
                    pst = self.hass.states.get(already_zones[0])
                    pv = pst.attributes.get("volume_level") if pst else None
                    if isinstance(pv, (int, float)):
                        target_vol = min(cap_vol, max(0.0, float(pv)))

                await self._safe_call(
                    "media_player",
                    "volume_mute",
                    {"entity_id": off_zones, "is_volume_muted": True},
                    ignore_errors=True,
                )
                await self._safe_call(
                    "media_player",
                    "volume_set",
                    {"entity_id": off_zones, "volume_level": target_vol},
                    ignore_errors=True,
                )
                await self._route_zones_hw(off_zones, spec, turn_on=True)
                await asyncio.sleep(0.15)
                await self._safe_call(
                    "media_player",
                    "volume_set",
                    {"entity_id": off_zones, "volume_level": target_vol},
                )
                await self._safe_call(
                    "media_player",
                    "volume_mute",
                    {"entity_id": off_zones, "is_volume_muted": False},
                )
                self._last_volume[room.room_id] = target_vol
                self._last_muted[room.room_id] = False
                now_m = time.monotonic()
                self._opt_vol_until[room.room_id] = now_m + OPTIMISTIC_HOLD_S
                self._opt_mute_until[room.room_id] = now_m + OPTIMISTIC_HOLD_S

            if switch_zones:
                for zone in switch_zones:
                    st = self.hass.states.get(zone)
                    raw_vol = st.attributes.get("volume_level") if st else None
                    if not isinstance(raw_vol, (int, float)) or float(raw_vol) > cap_vol:
                        await self._safe_call(
                            "media_player",
                            "volume_set",
                            {"entity_id": zone, "volume_level": cap_vol},
                        )
                        self._last_volume[room.room_id] = cap_vol
                        self._opt_vol_until[room.room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
                await self._route_zones_hw(switch_zones, spec, turn_on=False)

    async def _cap_avr_volume_hw(self, room: RoomSpec, *, settled_on_source: bool) -> None:
        """Fail-closed AVR volume cap: forces safe target if volume is unknown/None."""
        assert room.avr_entity is not None
        cur_st = self.hass.states.get(room.avr_entity)
        raw_vol = cur_st.attributes.get("volume_level") if cur_st is not None else None
        quiet = self._is_quiet_hours()
        trig = room.avr_wake_trigger_night if quiet else room.avr_wake_trigger_day
        targ = room.wake_vol_night if quiet else room.wake_vol_day

        if not isinstance(raw_vol, (int, float)):
            # Fail-closed: AVR timed out or has not reported volume yet -> force safe target
            await self._safe_call(
                "media_player",
                "volume_set",
                {"entity_id": room.avr_entity, "volume_level": targ},
                ignore_errors=True,
            )
            self._last_volume[room.room_id] = targ
            self._opt_vol_until[room.room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
            return

        cur_vol = float(raw_vol)
        if not settled_on_source and cur_vol > max(trig, targ):
            await self._safe_call(
                "media_player",
                "volume_set",
                {"entity_id": room.avr_entity, "volume_level": targ},
            )
            self._last_volume[room.room_id] = targ
            self._opt_vol_until[room.room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
        elif cur_vol > room.max_vol:
            await self._safe_call(
                "media_player",
                "volume_set",
                {"entity_id": room.avr_entity, "volume_level": room.max_vol},
            )
            self._last_volume[room.room_id] = room.max_vol
            self._opt_vol_until[room.room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
        else:
            self._last_volume[room.room_id] = cur_vol

    async def _wake_avr_and_route_hw(self, room: RoomSpec, spec: PoolSlotSpec) -> None:
        """Fail-closed AVR wake: mute matrix -> wake -> cap -> source -> re-cap -> unmute."""
        assert room.avr_entity is not None
        st_before = self.hass.states.get(room.avr_entity)
        was_off = st_before is None or st_before.state in OFF_STATES
        settled = (
            not was_off
            and st_before is not None
            and (not room.avr_source or st_before.attributes.get("source") == room.avr_source)
        )
        if not was_off and not settled:
            _LOGGER.info(
                "External AVR %s for '%s' is active on another source (%s); aborting route",
                room.avr_entity,
                room.name,
                st_before.attributes.get("source") if st_before is not None else None,
            )
            return

        self._avr_waking_until[room.room_id] = time.monotonic() + max(
            25.0, room.avr_wake_timeout_s + 13.0
        )
        pending_leave = self._avr_leave_timers.pop(room.room_id, None)
        if pending_leave is not None:
            pending_leave.cancel()

        matrix_zones = list(room.matrix_zones)
        try:

            # 1) Mute matrix line-out zone(s) BEFORE routing when waking/switching
            if not settled and matrix_zones:
                await self._safe_call(
                    "media_player",
                    "volume_mute",
                    {"entity_id": matrix_zones, "is_volume_muted": True},
                    ignore_errors=True,
                )
            if matrix_zones:
                await self._route_zones_hw(matrix_zones, spec, turn_on=True)

            # 2) Wake AVR if off/unavailable
            if was_off:
                await self._safe_call("media_player", "turn_on", {"entity_id": room.avr_entity})
                deadline = time.monotonic() + room.avr_wake_timeout_s
                while time.monotonic() < deadline:
                    if self.slot_for_room(room.room_id) is None:
                        return  # Room turned off mid-wake
                    cur_st = self.hass.states.get(room.avr_entity)
                    if (
                        cur_st is not None
                        and cur_st.state not in OFF_STATES
                        and cur_st.attributes.get("volume_level") is not None
                    ):
                        break
                    await asyncio.sleep(0.5)
                await asyncio.sleep(1.0)

            if self.slot_for_room(room.room_id) is None:
                return

            # 3) Cap AVR volume FIRST (fail-closed if None)
            await self._cap_avr_volume_hw(room, settled_on_source=settled)

            # 4) Select AVR source (+ 2s HDMI-CEC retry) and RE-CAP for per-input memory
            if not settled and room.avr_source:
                await self._safe_call(
                    "media_player",
                    "select_source",
                    {"entity_id": room.avr_entity, "source": room.avr_source},
                )
                await asyncio.sleep(2.0)
                if self.slot_for_room(room.room_id) is None:
                    return
                recheck = self.hass.states.get(room.avr_entity)
                if recheck is not None and recheck.attributes.get("source") != room.avr_source:
                    await self._safe_call(
                        "media_player",
                        "select_source",
                        {"entity_id": room.avr_entity, "source": room.avr_source},
                    )
                    await asyncio.sleep(0.5)
                await self._cap_avr_volume_hw(room, settled_on_source=False)

            # 5) Unmute & optionally lock matrix line-out to 1.0 unity AFTER AVR is settled
            if matrix_zones:
                if room.avr_matrix_unity:
                    await self._safe_call(
                        "media_player",
                        "volume_set",
                        {"entity_id": matrix_zones, "volume_level": 1.0},
                        ignore_errors=True,
                    )
                await self._safe_call(
                    "media_player",
                    "volume_mute",
                    {"entity_id": matrix_zones, "is_volume_muted": False},
                    ignore_errors=True,
                )

            # 6) Unmute AVR LAST
            final_st = self.hass.states.get(room.avr_entity)
            if final_st is not None and final_st.attributes.get("is_volume_muted") is True:
                await self._safe_call(
                    "media_player",
                    "volume_mute",
                    {"entity_id": room.avr_entity, "is_volume_muted": False},
                )
            self._last_muted[room.room_id] = False
            self._opt_mute_until[room.room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
        finally:
            self._avr_waking_until[room.room_id] = time.monotonic() + 5.0
            self._schedule_avr_post_wake_check(room.room_id, 5.5)

    async def _disconnect_room_hw(self, room: RoomSpec, *, power_off_avr: bool = True) -> None:
        async with self._room_locks[room.room_id]:
            if self.slot_for_room(room.room_id) is not None:
                return  # Room was freshly re-leased; do not stomp active session
            if room.matrix_zones:
                await self._safe_call(
                    "media_player",
                    "turn_off",
                    {"entity_id": list(room.matrix_zones)},
                    ignore_errors=True,
                )
            if room.has_avr and room.avr_entity and power_off_avr:
                st = self.hass.states.get(room.avr_entity)
                if (
                    st is not None
                    and st.state not in OFF_STATES
                    and (not room.avr_source or st.attributes.get("source") == room.avr_source)
                ):
                    await self._safe_call(
                        "media_player",
                        "turn_off",
                        {"entity_id": room.avr_entity},
                        ignore_errors=True,
                    )

    async def _stop_decoder_if_seq(self, slot: StreamSlot, expected_seq: int) -> None:
        """Send media_stop ONLY if slot has not been superseded by a newer lease."""
        if slot.session_seq != expected_seq:
            return
        await self._safe_call(
            "media_player",
            "media_stop",
            {"entity_id": slot.spec.decoder_entity},
            ignore_errors=True,
        )

    async def _teardown_hw(
        self, room_ids: list[str], stop_target: tuple[StreamSlot, int] | None
    ) -> None:
        if stop_target is not None:
            await self._stop_decoder_if_seq(stop_target[0], stop_target[1])
        for rid in room_ids:
            await self._disconnect_room_hw(self.rooms_by_id[rid], power_off_avr=True)

    async def _ensure_decoder_unity_hw(self, decoder_entity: str) -> None:
        st = self.hass.states.get(decoder_entity)
        if st is None:
            return
        if st.attributes.get("is_volume_muted") is True:
            await self._safe_call(
                "media_player",
                "volume_mute",
                {"entity_id": decoder_entity, "is_volume_muted": False},
                ignore_errors=True,
            )
        vol = st.attributes.get("volume_level")
        if not isinstance(vol, (int, float)) or float(vol) < 0.99:
            await self._safe_call(
                "media_player",
                "volume_set",
                {"entity_id": decoder_entity, "volume_level": 1.0},
                ignore_errors=True,
            )

    async def _safe_call(
        self,
        domain: str,
        service: str,
        data: dict[str, Any],
        *,
        ignore_errors: bool = False,
    ) -> None:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except Exception as err:
            if ignore_errors:
                _LOGGER.debug("Ignoring error in %s.%s(%s): %s", domain, service, data, err)
            else:
                _LOGGER.warning("Service %s.%s(%s) failed: %s", domain, service, data, err)
                raise

    # ---- Fast in-memory pool allocation (caller holds self._lock; ZERO I/O!) ----

    def _detach_slot_state_locked(
        self, slot: StreamSlot, *, keep_room: str | None = None
    ) -> tuple[list[str], tuple[StreamSlot, int]]:
        self._cancel_idle_timer(slot)
        self._cancel_grace_timer(slot)
        to_disconnect = [rid for rid in slot.members if rid != keep_room]
        slot.members.clear()
        slot.clear_media()
        slot.session_seq += 1
        return to_disconnect, (slot, slot.session_seq)

    def _detach_room_state_locked(self, room_id: str) -> tuple[StreamSlot, int] | None:
        """Remove room_id from its slot in memory. Returns (slot, seq) to stop if slot became empty."""
        slot = self.slot_for_room(room_id)
        if slot is None:
            return None
        slot.members = [rid for rid in slot.members if rid != room_id]
        if not slot.members:
            self._cancel_idle_timer(slot)
            self._cancel_grace_timer(slot)
            slot.clear_media()
            slot.session_seq += 1
            return (slot, slot.session_seq)
        return None

    def _pick_and_lease_slot_locked(
        self, room_id: str
    ) -> tuple[StreamSlot, bool, list[str], list[tuple[StreamSlot, int]]]:
        """Atomically pick & lease a slot BEFORE detaching follower.

        Returns: (slot, freshly_leased, rooms_to_disconnect, decoders_to_stop).
        """
        if not self.slots:
            raise HomeAssistantError(
                "No enabled stream slots are configured for this matrix audio pool."
            )

        existing = self.slot_for_room(room_id)
        if existing is not None and existing.leader == room_id:
            return existing, False, [], []

        # Choose target candidate FIRST (never mutate existing membership if pool is full)
        target: StreamSlot | None = None
        is_reclaim = False

        # 1) Free slot with live available decoder
        for slot in self.slots:
            if slot.is_free and self._is_decoder_available(slot.spec.decoder_entity):
                target = slot
                break

        # 2) Oldest idle/paused slot with live available decoder
        if target is None:
            idle_avail = [
                slot
                for slot in self.slots
                if not slot.is_free
                and slot.playback_state != MediaPlayerState.PLAYING
                and self._is_decoder_available(slot.spec.decoder_entity)
            ]
            if idle_avail:
                target = min(idle_avail, key=lambda s: s.last_activity)
                is_reclaim = True

        # 3) Any free slot (even if decoder briefly unavailable)
        if target is None:
            for slot in self.slots:
                if slot.is_free:
                    target = slot
                    break

        # 4) Any idle/paused slot
        if target is None:
            idle_any = [
                slot
                for slot in self.slots
                if not slot.is_free and slot.playback_state != MediaPlayerState.PLAYING
            ]
            if idle_any:
                target = min(idle_any, key=lambda s: s.last_activity)
                is_reclaim = True

        # 5) Single-slot mode seamless handover
        if target is None and len(self.slots) == 1 and self.reclaim_when_single:
            target = self.slots[0]
            is_reclaim = True

        if target is None:
            raise HomeAssistantError(
                f"All {len(self.slots)} active stream slots are in use. "
                "Join an existing session or turn off another room."
            )

        rooms_to_disconnect: list[str] = []
        decoders_to_stop: list[tuple[StreamSlot, int]] = []

        # Safe to reclaim target (if needed) and detach from previous slot
        if is_reclaim:
            _LOGGER.info(
                "Reclaiming slot %s (was %s) for %s", target.spec.slot_id, target.members, room_id
            )
            disc, _ = self._detach_slot_state_locked(target, keep_room=room_id)
            rooms_to_disconnect.extend(disc)

        if existing is not None and existing is not target:
            stop_target = self._detach_room_state_locked(room_id)
            if stop_target:
                decoders_to_stop.append(stop_target)

        self._clear_standby(room_id)
        target.members = [room_id]
        target.session_seq += 1
        target.last_activity = time.monotonic()
        if is_reclaim:
            decoders_to_stop.append((target, target.session_seq))
        return target, True, rooms_to_disconnect, decoders_to_stop

    # ---- Public room actions ----

    async def async_play_media(
        self,
        room_id: str,
        media_type: str,
        media_id: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        async with self._lock:
            room = self.rooms_by_id[room_id]
            if room.has_avr and self._is_avr_busy_elsewhere(room):
                raise HomeAssistantError(
                    f"External AVR for '{room.name}' is currently busy on another source."
                )

            slot, freshly_leased, disc_rooms, stop_decs = self._pick_and_lease_slot_locked(room_id)
            self._cancel_idle_timer(slot)
            slot.clear_media()  # Clear stale metadata from prior track
            slot.session_seq += 1
            my_seq = slot.session_seq
            stop_decs = [(s, my_seq if s is slot else seq) for s, seq in stop_decs]
            slot.last_activity = time.monotonic()
            slot.playback_state = MediaPlayerState.PLAYING
            slot.media_content_id = media_id
            slot.media_content_type = media_type
            slot.media_position = 0.0
            slot.media_position_updated_at = dt_util.utcnow()
            member_rooms = [self.rooms_by_id[mid] for mid in slot.members]
            pre_play_grace_s = (
                max((r.avr_wake_timeout_s + 10.0 for r in member_rooms if r.has_avr), default=15.0)
                + DECODER_START_GRACE_S
            )
            slot.start_grace_until = time.monotonic() + pre_play_grace_s
            slot.decoder_seen_playing = False

            meta = (extra or {}).get("metadata") if isinstance(extra, dict) else None
            if isinstance(meta, dict):
                slot.media_title = meta.get("title")
                slot.media_artist = meta.get("artist")
                slot.media_album_name = meta.get("album") or meta.get("albumName")
                dur = meta.get("duration")
                slot.media_duration = float(dur) if isinstance(dur, (int, float)) else None
                img = meta.get("imageUrl") or meta.get("album_art_uri")
                if (
                    not img
                    and isinstance(meta.get("images"), list)
                    and meta["images"]
                    and isinstance(meta["images"][0], dict)
                ):
                    img = meta["images"][0].get("url")
                slot.media_image_url = img

            members_snapshot = list(slot.members)
            spec = slot.spec

        self._notify_all()

        # Perform slow HW teardown + routing OUTSIDE self._lock
        for st_slot, st_seq in stop_decs:
            await self._stop_decoder_if_seq(st_slot, st_seq)
        for rid in disc_rooms:
            await self._disconnect_room_hw(self.rooms_by_id[rid], power_off_avr=True)

        try:
            for mid in members_snapshot:
                m_room = self.rooms_by_id[mid]
                if m_room.has_avr and self._is_avr_busy_elsewhere(m_room):
                    continue
                await self._route_room_hw(m_room, spec)

            # Abort silently if superseded or turned off while AVR was waking
            async with self._lock:
                if slot.session_seq != my_seq or slot.is_free:
                    return
                slot.decoder_seen_playing = False
                slot.start_grace_until = time.monotonic() + DECODER_START_GRACE_S

            await self._ensure_decoder_unity_hw(spec.decoder_entity)
            async with self._lock:
                if slot.session_seq != my_seq or slot.is_free:
                    return

            await self._safe_call(
                "media_player",
                "play_media",
                {
                    "entity_id": spec.decoder_entity,
                    "media_content_id": media_id,
                    "media_content_type": media_type or "music",
                    "enqueue": "replace",
                },
            )
            need_stop_seq: int | None = None
            async with self._lock:
                if slot.session_seq == my_seq and not slot.is_free:
                    self._arm_grace_window(slot)
                elif slot.is_free:
                    need_stop_seq = slot.session_seq
            if need_stop_seq is not None:
                await self._stop_decoder_if_seq(slot, need_stop_seq)
        except Exception:
            rollback_rooms: list[str] = []
            async with self._lock:
                if slot.session_seq == my_seq:
                    if freshly_leased:
                        rollback_rooms, _ = self._detach_slot_state_locked(slot)
                    else:
                        slot.playback_state = MediaPlayerState.IDLE
                        self._arm_idle_timer(slot, force=True)
            if rollback_rooms:
                await self._teardown_hw(rollback_rooms, None)
            self._notify_all()
            raise

        self._notify_all()

    async def async_media_play(self, room_id: str) -> None:
        async with self._lock:
            slot = self.slot_for_room(room_id)
            if slot is None:
                return
            self._cancel_idle_timer(slot)
            slot.playback_state = MediaPlayerState.PLAYING
            slot.last_activity = time.monotonic()
            self._arm_grace_window(slot)
            decoder = slot.spec.decoder_entity
            members = list(slot.members)
        await self._safe_call(
            "media_player", "media_play", {"entity_id": decoder}, ignore_errors=True
        )
        self._notify_rooms(members)

    async def async_media_pause(self, room_id: str) -> None:
        async with self._lock:
            slot = self.slot_for_room(room_id)
            if slot is None:
                return
            self._cancel_grace_timer(slot)
            slot.playback_state = MediaPlayerState.PAUSED
            slot.last_activity = time.monotonic()
            self._arm_idle_timer(slot, force=True)
            decoder = slot.spec.decoder_entity
            members = list(slot.members)
        await self._safe_call(
            "media_player", "media_pause", {"entity_id": decoder}, ignore_errors=True
        )
        self._notify_rooms(members)

    async def async_media_stop(self, room_id: str) -> None:
        """Stop leader's decoder while keeping group warm across track changes."""
        async with self._lock:
            slot = self.slot_for_room(room_id)
            if slot is None:
                return
            if len(slot.members) > 1 and slot.leader != room_id:
                _LOGGER.debug(
                    "Ignoring media_stop on follower %s (leader=%s)", room_id, slot.leader
                )
                return
            self._cancel_grace_timer(slot)
            slot.playback_state = MediaPlayerState.IDLE
            slot.decoder_seen_playing = False
            slot.start_grace_until = 0.0
            slot.last_activity = time.monotonic()
            slot.session_seq += 1
            self._arm_idle_timer(slot, force=True)
            stop_seq = slot.session_seq
            members = list(slot.members)
        await self._stop_decoder_if_seq(slot, stop_seq)
        self._notify_rooms(members)

    async def async_turn_on(self, room_id: str) -> None:
        """Mark room ready (IDLE) WITHOUT leasing a stream slot.

        Supports Music Assistant pre-join turn_on() even when 100% of pool slots
        are actively playing.
        """
        async with self._lock:
            room = self.rooms_by_id[room_id]
            if room.has_avr and self._is_avr_busy_elsewhere(room):
                raise HomeAssistantError(
                    f"External AVR for '{room.name}' is currently busy on another source."
                )
            if self.slot_for_room(room_id) is None:
                self._set_standby(room_id)
        self._notify_rooms([room_id])

    async def async_turn_off(self, room_id: str) -> None:
        """Turn off a room cleanly (never touches AVR if room was not leased)."""
        async with self._lock:
            was_standby = room_id in self._standby_rooms
            self._clear_standby(room_id)
            slot = self.slot_for_room(room_id)
            if slot is None:
                affected: list[str] = [room_id] if was_standby else []
                stop_target = None
            else:
                affected = list(slot.members)
                stop_target = self._detach_room_state_locked(room_id)
        if slot is None:
            if affected:
                self._notify_rooms(affected)
            return
        await self._disconnect_room_hw(self.rooms_by_id[room_id], power_off_avr=True)
        if stop_target is not None:
            await self._stop_decoder_if_seq(*stop_target)
        self._notify_rooms(affected)

    async def async_join(self, leader_id: str, member_entity_ids: list[str]) -> None:
        """Join rooms onto leader's matrix input with 0ms stream interruption & rollback safety."""
        async with self._lock:
            slot = self.slot_for_room(leader_id)
            leader_fresh = False
            disc_rooms: list[str] = []
            stop_decs: list[tuple[StreamSlot, int]] = []
            if slot is None:
                leader_room = self.rooms_by_id[leader_id]
                if leader_room.has_avr and self._is_avr_busy_elsewhere(leader_room):
                    raise HomeAssistantError(
                        f"External AVR for '{leader_room.name}' is currently busy on another source."
                    )
                slot, leader_fresh, disc_rooms, stop_decs = self._pick_and_lease_slot_locked(
                    leader_id
                )
                self._arm_idle_timer(slot)
            spec = slot.spec
            my_seq = slot.session_seq

        for st_slot, st_seq in stop_decs:
            await self._stop_decoder_if_seq(st_slot, st_seq)
        for rid in disc_rooms:
            await self._disconnect_room_hw(self.rooms_by_id[rid], power_off_avr=True)

        if leader_fresh:
            try:
                await self._route_room_hw(self.rooms_by_id[leader_id], spec)
            except Exception:
                rb_rooms: list[str] = []
                async with self._lock:
                    if slot.session_seq == my_seq:
                        rb_rooms, _ = self._detach_slot_state_locked(slot)
                if leader_id not in rb_rooms and self.slot_for_room(leader_id) is None:
                    rb_rooms.append(leader_id)
                await self._teardown_hw(rb_rooms, None)
                self._notify_all()
                raise

        for eid in member_entity_ids:
            mid = self.ids_by_entity_id.get(eid)
            if mid is None or mid == leader_id:
                continue
            m_room = self.rooms_by_id[mid]
            if m_room.has_avr and self._is_avr_busy_elsewhere(m_room):
                _LOGGER.info(
                    "Skipping join of '%s' because its external AVR is busy on another source",
                    m_room.name,
                )
                continue

            async with self._lock:
                if leader_id not in slot.members:
                    break
                if mid in slot.members:
                    continue
                prev_slot = self.slot_for_room(mid)
                prev_stop_dec = (
                    self._detach_room_state_locked(mid)
                    if (prev_slot is not None and prev_slot is not slot)
                    else None
                )
                self._clear_standby(mid)
                slot.members.append(mid)
                slot.last_activity = time.monotonic()

            if prev_stop_dec:
                await self._stop_decoder_if_seq(*prev_stop_dec)

            try:
                await self._route_room_hw(m_room, spec)
            except Exception as err:
                _LOGGER.warning(
                    "Failed routing %s into slot %s; rolling back member: %s",
                    mid,
                    spec.slot_id,
                    err,
                )
                async with self._lock:
                    rb_stop = self._detach_room_state_locked(mid) if mid in slot.members else None
                await self._disconnect_room_hw(m_room, power_off_avr=True)
                if rb_stop:
                    await self._stop_decoder_if_seq(*rb_stop)

        self._notify_all()

    async def async_unjoin(self, room_id: str) -> None:
        """Detach room_id from a multi-room matrix group (no-op on solo room)."""
        async with self._lock:
            slot = self.slot_for_room(room_id)
            if slot is None or len(slot.members) <= 1:
                return
            affected = list(slot.members)
            stop_target = self._detach_room_state_locked(room_id)
        await self._disconnect_room_hw(self.rooms_by_id[room_id], power_off_avr=True)
        if stop_target is not None:
            await self._stop_decoder_if_seq(*stop_target)
        self._notify_rooms(affected)

    async def async_set_volume_level(self, room_id: str, volume: float) -> None:
        """Set clamped room hardware volume under per-room lock with optimistic hold."""
        room = self.rooms_by_id[room_id]
        clamped = round(min(room.max_vol, max(0.0, float(volume))), 3)
        async with self._room_locks[room_id]:
            prev_vol = self._last_volume[room_id]
            self._last_volume[room_id] = clamped
            self._opt_vol_until[room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
            try:
                if self.slot_for_room(room_id) is not None:
                    if room.has_avr and room.avr_entity:
                        if not self._is_avr_busy_elsewhere(room):
                            st = self.hass.states.get(room.avr_entity)
                            if st is not None and st.state not in OFF_STATES:
                                await self._safe_call(
                                    "media_player",
                                    "volume_set",
                                    {"entity_id": room.avr_entity, "volume_level": clamped},
                                )
                    elif room.matrix_zones:
                        await self._safe_call(
                            "media_player",
                            "volume_set",
                            {"entity_id": list(room.matrix_zones), "volume_level": clamped},
                        )
            except Exception:
                self._last_volume[room_id] = prev_vol
                self._opt_vol_until[room_id] = 0.0
                raise
        self._notify_rooms([room_id])

    async def async_mute_volume(self, room_id: str, mute: bool) -> None:
        """Mute/unmute room hardware output under per-room lock with optimistic hold."""
        room = self.rooms_by_id[room_id]
        async with self._room_locks[room_id]:
            prev_mute = self._last_muted[room_id]
            self._last_muted[room_id] = mute
            self._opt_mute_until[room_id] = time.monotonic() + OPTIMISTIC_HOLD_S
            try:
                if self.slot_for_room(room_id) is not None:
                    if room.has_avr and room.avr_entity:
                        if not self._is_avr_busy_elsewhere(room):
                            st = self.hass.states.get(room.avr_entity)
                            if st is not None and st.state not in OFF_STATES:
                                await self._safe_call(
                                    "media_player",
                                    "volume_mute",
                                    {"entity_id": room.avr_entity, "is_volume_muted": mute},
                                )
                    elif room.matrix_zones:
                        await self._safe_call(
                            "media_player",
                            "volume_mute",
                            {"entity_id": list(room.matrix_zones), "is_volume_muted": mute},
                        )
            except Exception:
                self._last_muted[room_id] = prev_mute
                self._opt_mute_until[room_id] = 0.0
                raise
        self._notify_rooms([room_id])
