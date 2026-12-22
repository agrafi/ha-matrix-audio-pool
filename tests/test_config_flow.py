"""Unit tests for Matrix Audio Pool Config Flow and Menu-Driven Options Flow."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.data_entry_flow import AbortFlow, FlowResultType
import pytest

from custom_components.matrix_audio_pool.config_flow import (
    MatrixAudioPoolConfigFlow,
    MatrixAudioPoolOptionsFlow,
)
from custom_components.matrix_audio_pool.const import (
    CONF_HUB_NAME,
    CONF_IDLE_TIMEOUT,
    CONF_QUIET_HOUR_END,
    CONF_QUIET_HOUR_START,
    CONF_QUIET_HOURS_ENABLED,
    CONF_RECLAIM_WHEN_SINGLE,
    CONF_ROOMS,
    CONF_SLOTS,
    ROUTING_SELECT_SOURCE,
    ROUTING_TRIAD_AMS,
)


def _make_options_flow(options: dict[str, Any] | None = None) -> tuple[MatrixAudioPoolOptionsFlow, ConfigEntry]:
    entry = ConfigEntry(
        entry_id="entry_opts",
        title="Main Matrix",
        data={CONF_HUB_NAME: "Main Matrix"},
        options=options or {},
    )
    flow = MatrixAudioPoolOptionsFlow()
    flow._config_entry = entry
    return flow, entry


async def test_config_flow_creates_multiple_hubs_and_rejects_duplicate(hass: Any) -> None:
    flow = MatrixAudioPoolConfigFlow()
    flow.hass = hass

    # Initial form
    res = await flow.async_step_user()
    assert res["type"] == FlowResultType.FORM
    assert res["step_id"] == "user"

    # Empty name fails and preserves user_input
    res = await flow.async_step_user(
        {
            CONF_HUB_NAME: "   ",
            CONF_IDLE_TIMEOUT: 15,
            CONF_QUIET_HOURS_ENABLED: True,
            CONF_QUIET_HOUR_START: 23,
            CONF_QUIET_HOUR_END: 6,
            CONF_RECLAIM_WHEN_SINGLE: False,
        }
    )
    assert res["type"] == FlowResultType.FORM
    assert res["errors"][CONF_HUB_NAME] == "empty_name"
    # Schema preserves submitted idle timeout value as default
    validated = res["data_schema"]({})
    assert validated[CONF_IDLE_TIMEOUT] == 15

    # Valid hub 1
    res = await flow.async_step_user(
        {
            CONF_HUB_NAME: "Main Rack",
            CONF_IDLE_TIMEOUT: 12,
            CONF_QUIET_HOURS_ENABLED: True,
            CONF_QUIET_HOUR_START: 22,
            CONF_QUIET_HOUR_END: 7,
            CONF_RECLAIM_WHEN_SINGLE: True,
        }
    )
    assert res["type"] == FlowResultType.CREATE_ENTRY
    assert res["title"] == "Main Rack"
    assert res["options"][CONF_IDLE_TIMEOUT] == 12
    assert res["options"][CONF_SLOTS] == []
    assert res["options"][CONF_ROOMS] == []

    # Duplicate hub name aborts
    flow_dup = MatrixAudioPoolConfigFlow()
    flow_dup.hass = hass
    with pytest.raises(AbortFlow) as err:
        await flow_dup.async_step_user(
            {
                CONF_HUB_NAME: "Main Rack",
                CONF_IDLE_TIMEOUT: 10,
                CONF_QUIET_HOURS_ENABLED: True,
                CONF_QUIET_HOUR_START: 22,
                CONF_QUIET_HOUR_END: 7,
                CONF_RECLAIM_WHEN_SINGLE: True,
            }
        )
    assert err.value.reason == "already_configured"

    # Second distinct hub name succeeds (multi-hub support)
    flow2 = MatrixAudioPoolConfigFlow()
    flow2.hass = hass
    res2 = await flow2.async_step_user(
        {
            CONF_HUB_NAME: "Guest House Rack",
            CONF_IDLE_TIMEOUT: 10,
            CONF_QUIET_HOURS_ENABLED: False,
            CONF_QUIET_HOUR_START: 22,
            CONF_QUIET_HOUR_END: 7,
            CONF_RECLAIM_WHEN_SINGLE: True,
        }
    )
    assert res2["type"] == FlowResultType.CREATE_ENTRY
    assert res2["title"] == "Guest House Rack"


async def test_options_flow_menu_and_slot_crud() -> None:
    flow, entry = _make_options_flow()

    # Menu renders all 7 entries
    menu = await flow.async_step_init()
    assert menu["type"] == FlowResultType.MENU
    assert menu["menu_options"] == [
        "add_slot",
        "toggle_slots",
        "remove_slot",
        "add_room",
        "edit_room",
        "remove_room",
        "settings",
    ]

    # Empty slots abort on toggle/remove
    assert (await flow.async_step_toggle_slots())["reason"] == "no_slots"
    assert (await flow.async_step_remove_slot())["reason"] == "no_slots"

    # Validation: source_name required for select_source mode; preserves user_input
    err_res = await flow.async_step_add_slot(
        {
            "name": "Streamer 1",
            "decoder_entity": "media_player.streamer_1",
            "routing_mode": ROUTING_SELECT_SOURCE,
            "source_name": "",
            "enabled": True,
        }
    )
    assert err_res["type"] == FlowResultType.FORM
    assert err_res["errors"]["source_name"] == "source_name_required"

    # Valid select_source slot
    res1 = await flow.async_step_add_slot(
        {
            "name": "Streamer",
            "decoder_entity": "media_player.streamer_1",
            "routing_mode": ROUTING_SELECT_SOURCE,
            "source_name": "Input 1",
            "input_channel": 1,
            "enabled": True,
        }
    )
    assert res1["type"] == FlowResultType.CREATE_ENTRY
    entry.options = res1["data"]
    assert entry.options[CONF_SLOTS][0]["slot_id"] == "streamer"

    # Duplicate decoder rejected
    dup_res = await flow.async_step_add_slot(
        {
            "name": "Streamer",
            "decoder_entity": "media_player.streamer_1",
            "routing_mode": ROUTING_TRIAD_AMS,
            "enabled": True,
        }
    )
    assert dup_res["errors"]["decoder_entity"] == "duplicate_decoder"

    # Second slot with same name auto-slugifies to collision suffix "streamer_2" (triad_ams needs no source_name)
    res2 = await flow.async_step_add_slot(
        {
            "name": "Streamer",
            "decoder_entity": "media_player.streamer_2",
            "routing_mode": ROUTING_TRIAD_AMS,
            "input_channel": 9,
            "enabled": True,
        }
    )
    assert res2["type"] == FlowResultType.CREATE_ENTRY
    entry.options = res2["data"]
    assert [s["slot_id"] for s in entry.options[CONF_SLOTS]] == ["streamer", "streamer_2"]

    # Toggle slots: rejecting 0 selected, then disabling streamer_2
    tog_err = await flow.async_step_toggle_slots({"enabled_slots": []})
    assert tog_err["errors"]["enabled_slots"] == "no_slots_enabled"

    tog_ok = await flow.async_step_toggle_slots({"enabled_slots": ["streamer"]})
    entry.options = tog_ok["data"]
    assert entry.options[CONF_SLOTS][0]["enabled"] is True
    assert entry.options[CONF_SLOTS][1]["enabled"] is False

    # Remove slot
    rem_ok = await flow.async_step_remove_slot({"slot_id": "streamer_2"})
    entry.options = rem_ok["data"]
    assert [s["slot_id"] for s in entry.options[CONF_SLOTS]] == ["streamer"]


async def test_options_flow_room_crud_validation_and_settings() -> None:
    flow, entry = _make_options_flow()

    # Empty rooms abort on edit/remove
    assert (await flow.async_step_edit_room())["reason"] == "no_rooms"
    assert (await flow.async_step_remove_room())["reason"] == "no_rooms"

    # Validation: avr_source required when avr_entity set, and wake_vol > max_vol rejected
    bad_room = await flow.async_step_add_room(
        {
            "name": "Living Room",
            "matrix_zones": ["media_player.z_lr"],
            "wake_vol_day": 0.80,
            "wake_vol_night": 0.20,
            "max_vol": 0.55,
            "avr_entity": "media_player.avr",
            "avr_source": "",
        }
    )
    assert bad_room["type"] == FlowResultType.FORM
    assert bad_room["errors"]["avr_source"] == "avr_source_required"
    assert bad_room["errors"]["wake_vol_day"] == "volume_exceeds_max"

    # Valid room 1 (with AVR)
    ok1 = await flow.async_step_add_room(
        {
            "name": "Living Room",
            "matrix_zones": ["media_player.z_lr"],
            "wake_vol_day": 0.35,
            "wake_vol_night": 0.22,
            "max_vol": 0.55,
            "avr_entity": "media_player.avr",
            "avr_source": "CD",
            "avr_matrix_unity": True,
            "avr_wake_trigger_day": 0.42,
            "avr_wake_trigger_night": 0.28,
            "avr_wake_timeout_s": 12,
        }
    )
    assert ok1["type"] == FlowResultType.CREATE_ENTRY
    entry.options = ok1["data"]
    assert entry.options[CONF_ROOMS][0]["room_id"] == "living_room"

    # Valid room 2 with same display name gets collision suffix "living_room_2"
    ok2 = await flow.async_step_add_room(
        {
            "name": "Living Room",
            "matrix_zones": ["media_player.z_lr_2", "media_player.z_lr_3"],
            "wake_vol_day": 0.25,
            "wake_vol_night": 0.16,
            "max_vol": 0.70,
        }
    )
    entry.options = ok2["data"]
    assert [r["room_id"] for r in entry.options[CONF_ROOMS]] == ["living_room", "living_room_2"]

    # Edit room preserves room_id
    edit_form = await flow.async_step_edit_room({"room_id": "living_room_2"})
    assert edit_form["type"] == FlowResultType.FORM
    assert edit_form["step_id"] == "edit_room_form"

    edited = await flow.async_step_edit_room_form(
        {
            "name": "Patio Twin",
            "matrix_zones": ["media_player.z_lr_2", "media_player.z_lr_3"],
            "wake_vol_day": 0.30,
            "wake_vol_night": 0.18,
            "max_vol": 0.75,
        }
    )
    assert edited["type"] == FlowResultType.CREATE_ENTRY
    entry.options = edited["data"]
    assert entry.options[CONF_ROOMS][1]["room_id"] == "living_room_2"
    assert entry.options[CONF_ROOMS][1]["name"] == "Patio Twin"
    assert entry.options[CONF_ROOMS][1]["max_vol"] == 0.75

    # Remove room
    rem = await flow.async_step_remove_room({"room_id": "living_room"})
    entry.options = rem["data"]
    assert [r["room_id"] for r in entry.options[CONF_ROOMS]] == ["living_room_2"]

    # Settings step updates settings while preserving rooms
    upd = await flow.async_step_settings(
        {
            CONF_IDLE_TIMEOUT: 20,
            CONF_QUIET_HOURS_ENABLED: False,
            CONF_QUIET_HOUR_START: 23,
            CONF_QUIET_HOUR_END: 6,
            CONF_RECLAIM_WHEN_SINGLE: False,
        }
    )
    assert upd["type"] == FlowResultType.CREATE_ENTRY
    assert upd["data"][CONF_IDLE_TIMEOUT] == 20
    assert upd["data"][CONF_QUIET_HOURS_ENABLED] is False
    assert len(upd["data"][CONF_ROOMS]) == 1
