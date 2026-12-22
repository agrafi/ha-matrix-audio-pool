"""Self-contained Home Assistant stubs and test fixtures for Matrix Audio Pool."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntFlag, StrEnum
import re
import sys
import types
from typing import Any

import pytest


def _install_ha_stubs() -> None:
    """Install lightweight Home Assistant stubs when HA core is not installed."""
    if "homeassistant" in sys.modules:
        return

    def _mk_mod(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        sys.modules[name] = mod
        return mod

    ha = _mk_mod("homeassistant")
    ha_const = _mk_mod("homeassistant.const")
    ha_core = _mk_mod("homeassistant.core")
    ha_exc = _mk_mod("homeassistant.exceptions")
    ha_ce = _mk_mod("homeassistant.config_entries")
    ha_df = _mk_mod("homeassistant.data_entry_flow")
    ha_comp = _mk_mod("homeassistant.components")
    ha_mp = _mk_mod("homeassistant.components.media_player")
    ha_helpers = _mk_mod("homeassistant.helpers")
    ha_event = _mk_mod("homeassistant.helpers.event")
    ha_sel = _mk_mod("homeassistant.helpers.selector")
    ha_dr = _mk_mod("homeassistant.helpers.device_registry")
    ha_er = _mk_mod("homeassistant.helpers.entity_registry")
    ha_ep = _mk_mod("homeassistant.helpers.entity_platform")
    ha_util = _mk_mod("homeassistant.util")
    ha_dt = _mk_mod("homeassistant.util.dt")

    # homeassistant.const
    class Platform(StrEnum):
        MEDIA_PLAYER = "media_player"

    ha_const.Platform = Platform

    # homeassistant.exceptions
    class HomeAssistantError(Exception):
        pass

    ha_exc.HomeAssistantError = HomeAssistantError

    # homeassistant.data_entry_flow
    class FlowResultType(StrEnum):
        FORM = "form"
        CREATE_ENTRY = "create_entry"
        ABORT = "abort"
        MENU = "menu"

    class AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    ha_df.FlowResultType = FlowResultType
    ha_df.AbortFlow = AbortFlow

    # homeassistant.core
    def callback(func: Callable[..., Any]) -> Callable[..., Any]:
        return func

    @dataclass
    class State:
        entity_id: str
        state: str
        attributes: dict[str, Any] = field(default_factory=dict)

    @dataclass
    class Event:
        event_type: str
        data: dict[str, Any] = field(default_factory=dict)

    class StateMachine:
        def __init__(self) -> None:
            self._states: dict[str, State] = {}
            self._trackers: list[tuple[set[str], Callable[[Event], Any]]] = []

        def get(self, entity_id: str) -> State | None:
            return self._states.get(entity_id)

        def async_set(
            self,
            entity_id: str,
            state: str,
            attributes: dict[str, Any] | None = None,
        ) -> State:
            old_state = self._states.get(entity_id)
            new_state = State(entity_id=entity_id, state=str(state), attributes=dict(attributes or {}))
            self._states[entity_id] = new_state
            ev = Event(
                event_type="state_changed",
                data={
                    "entity_id": entity_id,
                    "old_state": old_state,
                    "new_state": new_state,
                },
            )
            for entities, cb in list(self._trackers):
                if entity_id in entities:
                    cb(ev)
            return new_state

        def register_tracker(
            self, entity_ids: list[str], cb: Callable[[Event], Any]
        ) -> Callable[[], None]:
            entry = (set(entity_ids), cb)
            self._trackers.append(entry)

            def _unsub() -> None:
                if entry in self._trackers:
                    self._trackers.remove(entry)

            return _unsub

    class ServiceRegistry:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict[str, Any]]] = []
            self.handler: Callable[[str, str, dict[str, Any]], Any] | None = None

        async def async_call(
            self,
            domain: str,
            service: str,
            service_data: dict[str, Any] | None = None,
            blocking: bool = False,
        ) -> None:
            data = dict(service_data or {})
            self.calls.append((domain, service, data))
            if self.handler is not None:
                res = self.handler(domain, service, data)
                if asyncio.iscoroutine(res):
                    await res

    class ConfigEntriesManager:
        def __init__(self) -> None:
            self.forwarded: list[tuple[Any, list[Any]]] = []
            self.unloaded: list[tuple[Any, list[Any]]] = []
            self.reloaded: list[str] = []

        async def async_forward_entry_setups(self, entry: Any, platforms: list[Any]) -> None:
            self.forwarded.append((entry, list(platforms)))

        async def async_unload_platforms(self, entry: Any, platforms: list[Any]) -> bool:
            self.unloaded.append((entry, list(platforms)))
            return True

        async def async_reload(self, entry_id: str) -> None:
            self.reloaded.append(entry_id)

    class HomeAssistant:
        def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
            self.loop = loop or asyncio.get_running_loop()
            self.states = StateMachine()
            self.services = ServiceRegistry()
            self.config_entries = ConfigEntriesManager()
            self.data: dict[str, Any] = {}
            self._configured_unique_ids: set[str] = set()

        def async_create_task(self, coro: Any) -> asyncio.Task[Any]:
            return self.loop.create_task(coro)

    ha_core.HomeAssistant = HomeAssistant
    ha_core.State = State
    ha_core.Event = Event
    ha_core.callback = callback

    # homeassistant.components.media_player
    class MediaPlayerState(StrEnum):
        OFF = "off"
        ON = "on"
        IDLE = "idle"
        PLAYING = "playing"
        PAUSED = "paused"
        STANDBY = "standby"
        BUFFERING = "buffering"

    class MediaPlayerDeviceClass(StrEnum):
        SPEAKER = "speaker"
        TV = "tv"
        RECEIVER = "receiver"

    class MediaPlayerEntityFeature(IntFlag):
        PAUSE = 1
        SEEK = 2
        VOLUME_SET = 4
        VOLUME_MUTE = 8
        PREVIOUS_TRACK = 16
        NEXT_TRACK = 32
        TURN_ON = 128
        TURN_OFF = 256
        PLAY_MEDIA = 512
        VOLUME_STEP = 1024
        SELECT_SOURCE = 2048
        STOP = 4096
        CLEAR_PLAYLIST = 8192
        PLAY = 16384
        SHUFFLE_SET = 32768
        SELECT_SOUND_MODE = 65536
        BROWSE_MEDIA = 131072
        REPEAT_SET = 262144
        GROUPING = 524288

    class MediaPlayerEntity:
        entity_id: str = ""
        hass: HomeAssistant | None = None
        _attr_unique_id: str | None = None
        _attr_suggested_object_id: str | None = None
        _attr_name: str | None = None
        _attr_icon: str | None = None
        _attr_device_info: Any = None
        _attr_should_poll: bool = False
        _attr_has_entity_name: bool = False
        _attr_device_class: Any = None
        _attr_supported_features: Any = MediaPlayerEntityFeature(0)

        def __init__(self) -> None:
            self._write_count = 0

        async def async_added_to_hass(self) -> None:
            return None

        async def async_will_remove_from_hass(self) -> None:
            return None

        def async_write_ha_state(self) -> None:
            self._write_count = getattr(self, "_write_count", 0) + 1

    ha_mp.MediaPlayerState = MediaPlayerState
    ha_mp.MediaPlayerDeviceClass = MediaPlayerDeviceClass
    ha_mp.MediaPlayerEntityFeature = MediaPlayerEntityFeature
    ha_mp.MediaPlayerEntity = MediaPlayerEntity

    # homeassistant.config_entries
    class ConfigEntry:
        def __class_getitem__(cls, _item: Any) -> type[ConfigEntry]:
            return cls

        def __init__(
            self,
            *,
            entry_id: str = "entry_1",
            title: str = "Matrix Audio Pool",
            data: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
            unique_id: str | None = None,
        ) -> None:
            self.entry_id = entry_id
            self.title = title
            self.data = dict(data or {})
            self.options = dict(options or {})
            self.unique_id = unique_id
            self.runtime_data: Any = None
            self._on_unload: list[Callable[[], Any]] = []
            self._update_listeners: list[Callable[..., Any]] = []

        def async_on_unload(self, cb: Callable[[], Any]) -> None:
            self._on_unload.append(cb)

        def add_update_listener(self, cb: Callable[..., Any]) -> Callable[[], None]:
            self._update_listeners.append(cb)

            def _remove() -> None:
                if cb in self._update_listeners:
                    self._update_listeners.remove(cb)

            return _remove

    class ConfigFlow:
        VERSION = 1

        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def __init__(self) -> None:
            self.hass: HomeAssistant | None = None
            self._unique_id: str | None = None

        async def async_set_unique_id(self, unique_id: str) -> None:
            self._unique_id = unique_id

        def _abort_if_unique_id_configured(self) -> None:
            if (
                self.hass is not None
                and self._unique_id is not None
                and self._unique_id in self.hass._configured_unique_ids
            ):
                raise AbortFlow("already_configured")

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": FlowResultType.FORM,
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(
            self,
            *,
            title: str,
            data: dict[str, Any],
            options: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            if self.hass is not None and self._unique_id is not None:
                self.hass._configured_unique_ids.add(self._unique_id)
            return {
                "type": FlowResultType.CREATE_ENTRY,
                "title": title,
                "data": data,
                "options": options or {},
            }

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": FlowResultType.ABORT, "reason": reason}

    class OptionsFlow:
        def __init__(self) -> None:
            self._config_entry: ConfigEntry | None = None

        @property
        def config_entry(self) -> ConfigEntry:
            assert self._config_entry is not None
            return self._config_entry

        def async_show_menu(self, *, step_id: str, menu_options: list[str]) -> dict[str, Any]:
            return {
                "type": FlowResultType.MENU,
                "step_id": step_id,
                "menu_options": list(menu_options),
            }

        def async_show_form(
            self,
            *,
            step_id: str,
            data_schema: Any = None,
            errors: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            return {
                "type": FlowResultType.FORM,
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(self, *, title: str, data: dict[str, Any]) -> dict[str, Any]:
            return {
                "type": FlowResultType.CREATE_ENTRY,
                "title": title,
                "data": data,
            }

        def async_abort(self, *, reason: str) -> dict[str, Any]:
            return {"type": FlowResultType.ABORT, "reason": reason}

    ha_ce.ConfigEntry = ConfigEntry
    ha_ce.ConfigFlow = ConfigFlow
    ha_ce.OptionsFlow = OptionsFlow
    ha_ce.FlowResultType = FlowResultType

    # homeassistant.helpers.event
    def async_track_state_change_event(
        hass: HomeAssistant,
        entity_ids: list[str],
        action: Callable[[Event], Any],
    ) -> Callable[[], None]:
        return hass.states.register_tracker(entity_ids, action)

    ha_event.async_track_state_change_event = async_track_state_change_event

    # homeassistant.helpers.selector
    class NumberSelectorMode(StrEnum):
        BOX = "box"
        SLIDER = "slider"

    class SelectSelectorMode(StrEnum):
        LIST = "list"
        DROPDOWN = "dropdown"

    class SelectOptionDict(dict):
        def __init__(self, *, value: str, label: str) -> None:
            super().__init__(value=value, label=label)

    @dataclass
    class TextSelectorConfig:
        multiline: bool = False

    class TextSelector:
        def __init__(self, config: TextSelectorConfig | None = None) -> None:
            self.config = config or TextSelectorConfig()

        def __call__(self, value: Any) -> str:
            return "" if value is None else str(value)

    class BooleanSelector:
        def __call__(self, value: Any) -> bool:
            return bool(value)

    class IconSelector:
        def __call__(self, value: Any) -> str:
            return "" if value is None else str(value)

    @dataclass
    class NumberSelectorConfig:
        min: float | None = None
        max: float | None = None
        step: float | None = None
        mode: NumberSelectorMode = NumberSelectorMode.BOX

    class NumberSelector:
        def __init__(self, config: NumberSelectorConfig) -> None:
            self.config = config

        def __call__(self, value: Any) -> float:
            num = float(value)
            if self.config.min is not None and num < self.config.min:
                raise ValueError(f"Value {num} < min {self.config.min}")
            if self.config.max is not None and num > self.config.max:
                raise ValueError(f"Value {num} > max {self.config.max}")
            return num

    @dataclass
    class EntitySelectorConfig:
        domain: str | list[str] | None = None
        multiple: bool = False

    class EntitySelector:
        def __init__(self, config: EntitySelectorConfig) -> None:
            self.config = config

        def __call__(self, value: Any) -> Any:
            if self.config.multiple:
                return list(value) if value is not None else []
            return value

    @dataclass
    class SelectSelectorConfig:
        options: list[Any]
        multiple: bool = False
        mode: SelectSelectorMode = SelectSelectorMode.DROPDOWN
        translation_key: str | None = None

    class SelectSelector:
        def __init__(self, config: SelectSelectorConfig) -> None:
            self.config = config

        def __call__(self, value: Any) -> Any:
            if self.config.multiple:
                return list(value) if value is not None else []
            return str(value)

    ha_sel.BooleanSelector = BooleanSelector
    ha_sel.EntitySelector = EntitySelector
    ha_sel.EntitySelectorConfig = EntitySelectorConfig
    ha_sel.IconSelector = IconSelector
    ha_sel.NumberSelector = NumberSelector
    ha_sel.NumberSelectorConfig = NumberSelectorConfig
    ha_sel.NumberSelectorMode = NumberSelectorMode
    ha_sel.SelectOptionDict = SelectOptionDict
    ha_sel.SelectSelector = SelectSelector
    ha_sel.SelectSelectorConfig = SelectSelectorConfig
    ha_sel.SelectSelectorMode = SelectSelectorMode
    ha_sel.TextSelector = TextSelector
    ha_sel.TextSelectorConfig = TextSelectorConfig

    # homeassistant.helpers.device_registry
    class DeviceInfo(dict):
        pass

    @dataclass
    class FakeDevice:
        id: str
        identifiers: set[tuple[str, str]]
        config_entries: set[str]

    class FakeDeviceRegistry:
        def __init__(self) -> None:
            self.devices: dict[str, FakeDevice] = {}

        def async_remove_device(self, device_id: str) -> None:
            self.devices.pop(device_id, None)

    def dr_async_get(hass: HomeAssistant) -> FakeDeviceRegistry:
        return hass.data.setdefault("_device_registry", FakeDeviceRegistry())

    def dr_async_entries_for_config_entry(
        registry: FakeDeviceRegistry, entry_id: str
    ) -> list[FakeDevice]:
        return [d for d in registry.devices.values() if entry_id in d.config_entries]

    ha_dr.DeviceInfo = DeviceInfo
    ha_dr.FakeDevice = FakeDevice
    ha_dr.async_get = dr_async_get
    ha_dr.async_entries_for_config_entry = dr_async_entries_for_config_entry

    # homeassistant.helpers.entity_registry
    @dataclass
    class FakeEntityEntry:
        entity_id: str
        unique_id: str
        config_entry_id: str

    class FakeEntityRegistry:
        def __init__(self) -> None:
            self.entities: dict[str, FakeEntityEntry] = {}

        def async_remove(self, entity_id: str) -> None:
            self.entities.pop(entity_id, None)

    def er_async_get(hass: HomeAssistant) -> FakeEntityRegistry:
        return hass.data.setdefault("_entity_registry", FakeEntityRegistry())

    def er_async_entries_for_config_entry(
        registry: FakeEntityRegistry, entry_id: str
    ) -> list[FakeEntityEntry]:
        return [e for e in registry.entities.values() if e.config_entry_id == entry_id]

    ha_er.FakeEntityEntry = FakeEntityEntry
    ha_er.async_get = er_async_get
    ha_er.async_entries_for_config_entry = er_async_entries_for_config_entry

    # homeassistant.helpers.entity_platform
    ha_ep.AddConfigEntryEntitiesCallback = Callable[..., Any]

    # homeassistant.util & dt
    def slugify(text: str | None) -> str:
        if not text:
            return ""
        s = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower())
        return s.strip("_")

    def now() -> datetime:
        return datetime.now(UTC)

    def utcnow() -> datetime:
        return datetime.now(UTC)

    def parse_datetime(val: str) -> datetime | None:
        try:
            return datetime.fromisoformat(val)
        except ValueError:
            return None

    ha_dt.now = now
    ha_dt.utcnow = utcnow
    ha_dt.parse_datetime = parse_datetime
    ha_util.dt = ha_dt
    ha_util.slugify = slugify

    # Attach submodules to parent packages
    ha.const = ha_const
    ha.core = ha_core
    ha.exceptions = ha_exc
    ha.config_entries = ha_ce
    ha.data_entry_flow = ha_df
    ha.components = ha_comp
    ha_comp.media_player = ha_mp
    ha.helpers = ha_helpers
    ha_helpers.event = ha_event
    ha_helpers.selector = ha_sel
    ha_helpers.device_registry = ha_dr
    ha_helpers.entity_registry = ha_er
    ha_helpers.entity_platform = ha_ep
    ha.util = ha_util


_install_ha_stubs()


@pytest.fixture
async def hass() -> Any:
    """Create a fresh stubbed HomeAssistant instance bound to the running event loop."""
    from homeassistant.core import HomeAssistant

    return HomeAssistant(loop=asyncio.get_running_loop())
