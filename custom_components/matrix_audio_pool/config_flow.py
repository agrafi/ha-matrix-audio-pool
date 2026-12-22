"""Config flow and menu-driven options flow for Matrix Audio Pool."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    IconSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
from homeassistant.util import slugify
import voluptuous as vol

from .const import (
    CONF_HUB_NAME,
    CONF_IDLE_TIMEOUT,
    CONF_QUIET_HOUR_END,
    CONF_QUIET_HOUR_START,
    CONF_QUIET_HOURS_ENABLED,
    CONF_RECLAIM_WHEN_SINGLE,
    CONF_ROOMS,
    CONF_SLOTS,
    DEFAULT_AVR_MATRIX_UNITY,
    DEFAULT_AVR_WAKE_TIMEOUT_S,
    DEFAULT_AVR_WAKE_TRIGGER_DAY,
    DEFAULT_AVR_WAKE_TRIGGER_NIGHT,
    DEFAULT_HUB_NAME,
    DEFAULT_ICON,
    DEFAULT_IDLE_TIMEOUT_MINUTES,
    DEFAULT_MAX_VOL,
    DEFAULT_QUIET_HOUR_END,
    DEFAULT_QUIET_HOUR_START,
    DEFAULT_QUIET_HOURS_ENABLED,
    DEFAULT_RECLAIM_WHEN_SINGLE,
    DEFAULT_WAKE_VOL_DAY,
    DEFAULT_WAKE_VOL_NIGHT,
    DOMAIN,
    ROUTING_MODES,
    ROUTING_SELECT_SOURCE,
    PoolSlotSpec,
    RoomSpec,
)


def _unique_slug(raw: str, existing: set[str], fallback: str) -> str:
    """Return a unique slugified identifier with numeric collision suffix."""
    base = slugify(raw) or fallback
    if base not in existing:
        return base
    idx = 2
    while f"{base}_{idx}" in existing:
        idx += 1
    return f"{base}_{idx}"


def _optional_suggested(key: str, value: Any) -> vol.Optional:
    """Create a vol.Optional with suggested_value only when value is non-empty."""
    if value is not None and value != "":
        return vol.Optional(key, description={"suggested_value": value})
    return vol.Optional(key)


def _settings_schema(defaults: dict[str, Any], *, include_name: bool = False) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if include_name:
        fields[
            vol.Required(
                CONF_HUB_NAME,
                default=defaults.get(CONF_HUB_NAME, DEFAULT_HUB_NAME),
            )
        ] = TextSelector(TextSelectorConfig())

    fields[
        vol.Required(
            CONF_IDLE_TIMEOUT,
            default=int(defaults.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT_MINUTES)),
        )
    ] = NumberSelector(NumberSelectorConfig(min=1, max=60, step=1, mode=NumberSelectorMode.BOX))
    fields[
        vol.Required(
            CONF_QUIET_HOURS_ENABLED,
            default=bool(defaults.get(CONF_QUIET_HOURS_ENABLED, DEFAULT_QUIET_HOURS_ENABLED)),
        )
    ] = BooleanSelector()
    fields[
        vol.Required(
            CONF_QUIET_HOUR_START,
            default=int(defaults.get(CONF_QUIET_HOUR_START, DEFAULT_QUIET_HOUR_START)),
        )
    ] = NumberSelector(NumberSelectorConfig(min=0, max=23, step=1, mode=NumberSelectorMode.BOX))
    fields[
        vol.Required(
            CONF_QUIET_HOUR_END,
            default=int(defaults.get(CONF_QUIET_HOUR_END, DEFAULT_QUIET_HOUR_END)),
        )
    ] = NumberSelector(NumberSelectorConfig(min=0, max=23, step=1, mode=NumberSelectorMode.BOX))
    fields[
        vol.Required(
            CONF_RECLAIM_WHEN_SINGLE,
            default=bool(defaults.get(CONF_RECLAIM_WHEN_SINGLE, DEFAULT_RECLAIM_WHEN_SINGLE)),
        )
    ] = BooleanSelector()
    return vol.Schema(fields)


def _slot_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required("name", default=d.get("name", "")): TextSelector(TextSelectorConfig()),
            _optional_suggested("decoder_entity", d.get("decoder_entity")): EntitySelector(
                EntitySelectorConfig(domain="media_player")
            ),
            vol.Required(
                "routing_mode",
                default=d.get("routing_mode", ROUTING_SELECT_SOURCE),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(ROUTING_MODES),
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="routing_mode",
                )
            ),
            _optional_suggested("source_name", d.get("source_name", "")): TextSelector(
                TextSelectorConfig()
            ),
            _optional_suggested("input_channel", d.get("input_channel")): NumberSelector(
                NumberSelectorConfig(min=1, max=64, step=1, mode=NumberSelectorMode.BOX)
            ),
            vol.Required("enabled", default=bool(d.get("enabled", True))): BooleanSelector(),
        }
    )


def _room_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required("name", default=d.get("name", "")): TextSelector(TextSelectorConfig()),
            vol.Required(
                "matrix_zones",
                default=list(d.get("matrix_zones", [])),
            ): EntitySelector(EntitySelectorConfig(domain="media_player", multiple=True)),
            _optional_suggested("icon", d.get("icon") or DEFAULT_ICON): IconSelector(),
            vol.Required(
                "wake_vol_day",
                default=float(d.get("wake_vol_day", DEFAULT_WAKE_VOL_DAY)),
            ): NumberSelector(
                NumberSelectorConfig(min=0.0, max=1.0, step=0.01, mode=NumberSelectorMode.SLIDER)
            ),
            vol.Required(
                "wake_vol_night",
                default=float(d.get("wake_vol_night", DEFAULT_WAKE_VOL_NIGHT)),
            ): NumberSelector(
                NumberSelectorConfig(min=0.0, max=1.0, step=0.01, mode=NumberSelectorMode.SLIDER)
            ),
            vol.Required(
                "max_vol",
                default=float(d.get("max_vol", DEFAULT_MAX_VOL)),
            ): NumberSelector(
                NumberSelectorConfig(min=0.05, max=1.0, step=0.01, mode=NumberSelectorMode.SLIDER)
            ),
            _optional_suggested("avr_entity", d.get("avr_entity")): EntitySelector(
                EntitySelectorConfig(domain="media_player")
            ),
            _optional_suggested("avr_source", d.get("avr_source")): TextSelector(
                TextSelectorConfig()
            ),
            vol.Required(
                "avr_matrix_unity",
                default=bool(d.get("avr_matrix_unity", DEFAULT_AVR_MATRIX_UNITY)),
            ): BooleanSelector(),
            vol.Required(
                "avr_wake_trigger_day",
                default=float(d.get("avr_wake_trigger_day", DEFAULT_AVR_WAKE_TRIGGER_DAY)),
            ): NumberSelector(
                NumberSelectorConfig(min=0.0, max=1.0, step=0.01, mode=NumberSelectorMode.SLIDER)
            ),
            vol.Required(
                "avr_wake_trigger_night",
                default=float(d.get("avr_wake_trigger_night", DEFAULT_AVR_WAKE_TRIGGER_NIGHT)),
            ): NumberSelector(
                NumberSelectorConfig(min=0.0, max=1.0, step=0.01, mode=NumberSelectorMode.SLIDER)
            ),
            vol.Required(
                "avr_wake_timeout_s",
                default=float(d.get("avr_wake_timeout_s", DEFAULT_AVR_WAKE_TIMEOUT_S)),
            ): NumberSelector(
                NumberSelectorConfig(min=1, max=60, step=1, mode=NumberSelectorMode.BOX)
            ),
        }
    )


def _validate_room_input(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not str(user_input.get("name", "")).strip():
        errors["name"] = "empty_name"
    zones = user_input.get("matrix_zones") or []
    if not zones:
        errors["matrix_zones"] = "matrix_zones_required"

    max_vol = float(user_input.get("max_vol", DEFAULT_MAX_VOL))
    wake_day = float(user_input.get("wake_vol_day", DEFAULT_WAKE_VOL_DAY))
    wake_night = float(user_input.get("wake_vol_night", DEFAULT_WAKE_VOL_NIGHT))
    if wake_day > max_vol:
        errors["wake_vol_day"] = "volume_exceeds_max"
    if wake_night > max_vol:
        errors["wake_vol_night"] = "volume_exceeds_max"

    avr_entity = str(user_input.get("avr_entity") or "").strip()
    avr_source = str(user_input.get("avr_source") or "").strip()
    if avr_entity and not avr_source:
        errors["avr_source"] = "avr_source_required"
    return errors


class MatrixAudioPoolConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Matrix Audio Pool."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> Any:
        """Create a new Matrix Audio Pool hub."""
        errors: dict[str, str] = {}
        if user_input is not None:
            hub_name = str(user_input.get(CONF_HUB_NAME, "")).strip()
            if not hub_name:
                errors[CONF_HUB_NAME] = "empty_name"
            else:
                uid = slugify(hub_name) or DOMAIN
                await self.async_set_unique_id(uid)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=hub_name,
                    data={CONF_HUB_NAME: hub_name},
                    options={
                        CONF_IDLE_TIMEOUT: int(user_input[CONF_IDLE_TIMEOUT]),
                        CONF_QUIET_HOURS_ENABLED: bool(user_input[CONF_QUIET_HOURS_ENABLED]),
                        CONF_QUIET_HOUR_START: int(user_input[CONF_QUIET_HOUR_START]),
                        CONF_QUIET_HOUR_END: int(user_input[CONF_QUIET_HOUR_END]),
                        CONF_RECLAIM_WHEN_SINGLE: bool(user_input[CONF_RECLAIM_WHEN_SINGLE]),
                        CONF_SLOTS: [],
                        CONF_ROOMS: [],
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_settings_schema(user_input or {}, include_name=True),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MatrixAudioPoolOptionsFlow()


class MatrixAudioPoolOptionsFlow(OptionsFlow):
    """Menu-driven options flow for managing slots, rooms, and pool settings."""

    def __init__(self) -> None:
        self._editing_room_id: str | None = None

    def _current_options(self) -> dict[str, Any]:
        opts = deepcopy(dict(self.config_entry.options))
        opts.setdefault(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT_MINUTES)
        opts.setdefault(CONF_QUIET_HOURS_ENABLED, DEFAULT_QUIET_HOURS_ENABLED)
        opts.setdefault(CONF_QUIET_HOUR_START, DEFAULT_QUIET_HOUR_START)
        opts.setdefault(CONF_QUIET_HOUR_END, DEFAULT_QUIET_HOUR_END)
        opts.setdefault(CONF_RECLAIM_WHEN_SINGLE, DEFAULT_RECLAIM_WHEN_SINGLE)
        opts.setdefault(CONF_SLOTS, [])
        opts.setdefault(CONF_ROOMS, [])
        return opts

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> Any:
        """Show the options menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "add_slot",
                "toggle_slots",
                "remove_slot",
                "add_room",
                "edit_room",
                "remove_room",
                "settings",
            ],
        )

    async def async_step_add_slot(self, user_input: dict[str, Any] | None = None) -> Any:
        """Add a physical decoder/streamer slot to the pool."""
        errors: dict[str, str] = {}
        options = self._current_options()
        existing_slots: list[dict[str, Any]] = options[CONF_SLOTS]

        if user_input is not None:
            name = str(user_input.get("name", "")).strip()
            decoder = str(user_input.get("decoder_entity") or "").strip()
            routing_mode = str(user_input.get("routing_mode", ROUTING_SELECT_SOURCE))
            source_name = str(user_input.get("source_name") or "").strip()

            if not name:
                errors["name"] = "empty_name"
            if not decoder:
                errors["decoder_entity"] = "required"
            elif any(s.get("decoder_entity") == decoder for s in existing_slots):
                errors["decoder_entity"] = "duplicate_decoder"
            if routing_mode == ROUTING_SELECT_SOURCE and not source_name:
                errors["source_name"] = "source_name_required"

            if not errors:
                existing_ids = {str(s["slot_id"]) for s in existing_slots if "slot_id" in s}
                slot_id = _unique_slug(name, existing_ids, fallback="slot")
                raw_ch = user_input.get("input_channel")
                spec = PoolSlotSpec.from_dict(
                    {
                        "slot_id": slot_id,
                        "name": name,
                        "decoder_entity": decoder,
                        "routing_mode": routing_mode,
                        "source_name": source_name,
                        "input_channel": int(raw_ch) if raw_ch not in (None, "") else None,
                        "enabled": bool(user_input.get("enabled", True)),
                    }
                )
                existing_slots.append(spec.to_dict())
                return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id="add_slot",
            data_schema=_slot_schema(user_input),
            errors=errors,
        )

    async def async_step_toggle_slots(self, user_input: dict[str, Any] | None = None) -> Any:
        """Enable or disable configured pool slots."""
        options = self._current_options()
        slots: list[dict[str, Any]] = options[CONF_SLOTS]
        if not slots:
            return self.async_abort(reason="no_slots")

        errors: dict[str, str] = {}
        if user_input is not None:
            selected = set(user_input.get("enabled_slots") or [])
            if not selected:
                errors["enabled_slots"] = "no_slots_enabled"
            else:
                for slot in slots:
                    slot["enabled"] = slot["slot_id"] in selected
                return self.async_create_entry(title="", data=options)

        default_selected = (
            list(user_input.get("enabled_slots") or [])
            if user_input is not None
            else [s["slot_id"] for s in slots if s.get("enabled", True)]
        )
        select_options = [
            SelectOptionDict(
                value=str(s["slot_id"]),
                label=f"{s.get('name', s['slot_id'])} ({s.get('decoder_entity', '')})",
            )
            for s in slots
        ]
        schema = vol.Schema(
            {
                vol.Required("enabled_slots", default=default_selected): SelectSelector(
                    SelectSelectorConfig(
                        options=select_options,
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="toggle_slots",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_remove_slot(self, user_input: dict[str, Any] | None = None) -> Any:
        """Remove a stream slot from the pool."""
        options = self._current_options()
        slots: list[dict[str, Any]] = options[CONF_SLOTS]
        if not slots:
            return self.async_abort(reason="no_slots")

        if user_input is not None:
            target_id = user_input["slot_id"]
            options[CONF_SLOTS] = [s for s in slots if s.get("slot_id") != target_id]
            return self.async_create_entry(title="", data=options)

        select_options = [
            SelectOptionDict(
                value=str(s["slot_id"]),
                label=f"{s.get('name', s['slot_id'])} ({s.get('decoder_entity', '')})",
            )
            for s in slots
        ]
        return self.async_show_form(
            step_id="remove_slot",
            data_schema=vol.Schema(
                {
                    vol.Required("slot_id"): SelectSelector(
                        SelectSelectorConfig(
                            options=select_options,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_add_room(self, user_input: dict[str, Any] | None = None) -> Any:
        """Add a logical room backed by one or more matrix zones (and optional AVR)."""
        errors: dict[str, str] = {}
        options = self._current_options()
        rooms: list[dict[str, Any]] = options[CONF_ROOMS]

        if user_input is not None:
            errors = _validate_room_input(user_input)
            if not errors:
                name = str(user_input["name"]).strip()
                existing_ids = {str(r["room_id"]) for r in rooms if "room_id" in r}
                room_id = _unique_slug(name, existing_ids, fallback="room")
                spec = RoomSpec.from_dict({**user_input, "room_id": room_id, "name": name})
                rooms.append(spec.to_dict())
                return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id="add_room",
            data_schema=_room_schema(user_input),
            errors=errors,
        )

    async def async_step_edit_room(self, user_input: dict[str, Any] | None = None) -> Any:
        """Choose a room to edit."""
        options = self._current_options()
        rooms: list[dict[str, Any]] = options[CONF_ROOMS]
        if not rooms:
            return self.async_abort(reason="no_rooms")

        if user_input is not None:
            self._editing_room_id = str(user_input["room_id"])
            return await self.async_step_edit_room_form()

        select_options = [
            SelectOptionDict(
                value=str(r["room_id"]),
                label=str(r.get("name", r["room_id"])),
            )
            for r in rooms
        ]
        return self.async_show_form(
            step_id="edit_room",
            data_schema=vol.Schema(
                {
                    vol.Required("room_id"): SelectSelector(
                        SelectSelectorConfig(
                            options=select_options,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_edit_room_form(self, user_input: dict[str, Any] | None = None) -> Any:
        """Edit an existing room's configuration."""
        options = self._current_options()
        rooms: list[dict[str, Any]] = options[CONF_ROOMS]
        target_idx = next(
            (i for i, r in enumerate(rooms) if r.get("room_id") == self._editing_room_id),
            None,
        )
        if target_idx is None:
            return self.async_abort(reason="no_rooms")

        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_room_input(user_input)
            if not errors:
                name = str(user_input["name"]).strip()
                spec = RoomSpec.from_dict(
                    {**user_input, "room_id": self._editing_room_id, "name": name}
                )
                rooms[target_idx] = spec.to_dict()
                return self.async_create_entry(title="", data=options)

        defaults = user_input if user_input is not None else rooms[target_idx]
        return self.async_show_form(
            step_id="edit_room_form",
            data_schema=_room_schema(defaults),
            errors=errors,
        )

    async def async_step_remove_room(self, user_input: dict[str, Any] | None = None) -> Any:
        """Remove a room from the pool."""
        options = self._current_options()
        rooms: list[dict[str, Any]] = options[CONF_ROOMS]
        if not rooms:
            return self.async_abort(reason="no_rooms")

        if user_input is not None:
            target_id = user_input["room_id"]
            options[CONF_ROOMS] = [r for r in rooms if r.get("room_id") != target_id]
            return self.async_create_entry(title="", data=options)

        select_options = [
            SelectOptionDict(
                value=str(r["room_id"]),
                label=str(r.get("name", r["room_id"])),
            )
            for r in rooms
        ]
        return self.async_show_form(
            step_id="remove_room",
            data_schema=vol.Schema(
                {
                    vol.Required("room_id"): SelectSelector(
                        SelectSelectorConfig(
                            options=select_options,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> Any:
        """Update pool-wide idle timeout, quiet hours, and single-slot reclaim settings."""
        options = self._current_options()
        if user_input is not None:
            options[CONF_IDLE_TIMEOUT] = int(user_input[CONF_IDLE_TIMEOUT])
            options[CONF_QUIET_HOURS_ENABLED] = bool(user_input[CONF_QUIET_HOURS_ENABLED])
            options[CONF_QUIET_HOUR_START] = int(user_input[CONF_QUIET_HOUR_START])
            options[CONF_QUIET_HOUR_END] = int(user_input[CONF_QUIET_HOUR_END])
            options[CONF_RECLAIM_WHEN_SINGLE] = bool(user_input[CONF_RECLAIM_WHEN_SINGLE])
            return self.async_create_entry(title="", data=options)

        return self.async_show_form(
            step_id="settings",
            data_schema=_settings_schema(options, include_name=False),
        )
