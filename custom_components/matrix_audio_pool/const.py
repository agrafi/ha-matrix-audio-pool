"""Constants and data models for Matrix Audio Pool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DOMAIN = "matrix_audio_pool"

# Routing modes
ROUTING_SELECT_SOURCE = "select_source"
ROUTING_TRIAD_AMS = "triad_ams"
ROUTING_MODES: tuple[str, ...] = (ROUTING_SELECT_SOURCE, ROUTING_TRIAD_AMS)

# Configuration & options keys
CONF_HUB_NAME = "name"
CONF_SLOTS = "slots"
CONF_ROOMS = "rooms"
CONF_IDLE_TIMEOUT = "idle_timeout_minutes"
CONF_RECLAIM_WHEN_SINGLE = "reclaim_when_single_slot"
CONF_QUIET_HOURS_ENABLED = "quiet_hours_enabled"
CONF_QUIET_HOUR_START = "quiet_hour_start"
CONF_QUIET_HOUR_END = "quiet_hour_end"

# Defaults
DEFAULT_HUB_NAME = "Matrix Audio Pool"
DEFAULT_IDLE_TIMEOUT_MINUTES = 10
DEFAULT_RECLAIM_WHEN_SINGLE = True
DEFAULT_QUIET_HOURS_ENABLED = True
DEFAULT_QUIET_HOUR_START = 22
DEFAULT_QUIET_HOUR_END = 7

DEFAULT_ICON = "mdi:speaker"
DEFAULT_WAKE_VOL_DAY = 0.25
DEFAULT_WAKE_VOL_NIGHT = 0.16
DEFAULT_MAX_VOL = 0.70

DEFAULT_AVR_MATRIX_UNITY = True
DEFAULT_AVR_WAKE_TRIGGER_DAY = 0.42
DEFAULT_AVR_WAKE_TRIGGER_NIGHT = 0.28
DEFAULT_AVR_WAKE_TIMEOUT_S = 12.0

# Runtime timing constants
DECODER_START_GRACE_S = 6.0
AVR_EXTERNAL_LEAVE_DEBOUNCE_S = 4.0
OPTIMISTIC_HOLD_S = 2.5
STANDBY_MAX_TIMEOUT_S = 120.0

OFF_STATES = frozenset({"off", "unavailable", "unknown"})
UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})


@dataclass(frozen=True, slots=True)
class PoolSlotSpec:
    """One physical audio decoder/streamer feeding one audio matrix input."""

    slot_id: str
    name: str
    decoder_entity: str
    routing_mode: str = ROUTING_SELECT_SOURCE
    source_name: str = ""
    input_channel: int | None = None
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PoolSlotSpec:
        """Create a PoolSlotSpec from a serialized config/options dict."""
        raw_ch = data.get("input_channel")
        input_ch: int | None = None
        if raw_ch is not None and raw_ch != "":
            try:
                input_ch = int(raw_ch)
            except (TypeError, ValueError):
                input_ch = None

        routing_mode = str(data.get("routing_mode", ROUTING_SELECT_SOURCE))
        if routing_mode not in ROUTING_MODES:
            routing_mode = ROUTING_SELECT_SOURCE

        slot_id = str(data["slot_id"])
        return cls(
            slot_id=slot_id,
            name=str(data.get("name") or slot_id),
            decoder_entity=str(data["decoder_entity"]),
            routing_mode=routing_mode,
            source_name=str(data.get("source_name") or "").strip(),
            input_channel=input_ch,
            enabled=bool(data.get("enabled", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this slot spec to a JSON-safe dict."""
        out: dict[str, Any] = {
            "slot_id": self.slot_id,
            "name": self.name,
            "decoder_entity": self.decoder_entity,
            "routing_mode": self.routing_mode,
            "source_name": self.source_name,
            "enabled": self.enabled,
        }
        if self.input_channel is not None:
            out["input_channel"] = self.input_channel
        return out


@dataclass(frozen=True, slots=True)
class RoomSpec:
    """One logical room exposed to Home Assistant and Music Assistant."""

    room_id: str
    name: str
    matrix_zones: tuple[str, ...]
    icon: str = DEFAULT_ICON
    wake_vol_day: float = DEFAULT_WAKE_VOL_DAY
    wake_vol_night: float = DEFAULT_WAKE_VOL_NIGHT
    max_vol: float = DEFAULT_MAX_VOL
    avr_entity: str | None = None
    avr_source: str | None = None
    avr_matrix_unity: bool = DEFAULT_AVR_MATRIX_UNITY
    avr_wake_trigger_day: float = DEFAULT_AVR_WAKE_TRIGGER_DAY
    avr_wake_trigger_night: float = DEFAULT_AVR_WAKE_TRIGGER_NIGHT
    avr_wake_timeout_s: float = DEFAULT_AVR_WAKE_TIMEOUT_S

    @property
    def has_avr(self) -> bool:
        """Return True if this room routes through an external AVR."""
        return bool(self.avr_entity)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoomSpec:
        """Create a RoomSpec from a serialized config/options dict."""
        raw_zones = data.get("matrix_zones") or ()
        if isinstance(raw_zones, str):
            zones: tuple[str, ...] = (raw_zones,) if raw_zones else ()
        else:
            zones = tuple(str(z) for z in raw_zones if z)

        avr_ent = str(data.get("avr_entity") or "").strip() or None
        avr_src = str(data.get("avr_source") or "").strip() or None

        max_v = min(1.0, max(0.05, float(data.get("max_vol", DEFAULT_MAX_VOL))))
        wake_d = min(max_v, max(0.0, float(data.get("wake_vol_day", DEFAULT_WAKE_VOL_DAY))))
        wake_n = min(max_v, max(0.0, float(data.get("wake_vol_night", DEFAULT_WAKE_VOL_NIGHT))))
        trig_d = max(
            wake_d,
            min(max_v, max(0.0, float(data.get("avr_wake_trigger_day", DEFAULT_AVR_WAKE_TRIGGER_DAY)))),
        )
        trig_n = max(
            wake_n,
            min(
                max_v,
                max(0.0, float(data.get("avr_wake_trigger_night", DEFAULT_AVR_WAKE_TRIGGER_NIGHT))),
            ),
        )
        wake_to = max(1.0, min(60.0, float(data.get("avr_wake_timeout_s", DEFAULT_AVR_WAKE_TIMEOUT_S))))

        room_id = str(data["room_id"])
        return cls(
            room_id=room_id,
            name=str(data.get("name") or room_id),
            matrix_zones=zones,
            icon=str(data.get("icon") or "").strip() or DEFAULT_ICON,
            wake_vol_day=wake_d,
            wake_vol_night=wake_n,
            max_vol=max_v,
            avr_entity=avr_ent,
            avr_source=avr_src,
            avr_matrix_unity=bool(data.get("avr_matrix_unity", DEFAULT_AVR_MATRIX_UNITY)),
            avr_wake_trigger_day=trig_d,
            avr_wake_trigger_night=trig_n,
            avr_wake_timeout_s=wake_to,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize this room spec to a JSON-safe dict."""
        out: dict[str, Any] = {
            "room_id": self.room_id,
            "name": self.name,
            "matrix_zones": list(self.matrix_zones),
            "icon": self.icon,
            "wake_vol_day": self.wake_vol_day,
            "wake_vol_night": self.wake_vol_night,
            "max_vol": self.max_vol,
        }
        if self.avr_entity:
            out["avr_entity"] = self.avr_entity
            out["avr_source"] = self.avr_source or ""
            out["avr_matrix_unity"] = self.avr_matrix_unity
            out["avr_wake_trigger_day"] = self.avr_wake_trigger_day
            out["avr_wake_trigger_night"] = self.avr_wake_trigger_night
            out["avr_wake_timeout_s"] = self.avr_wake_timeout_s
        return out
