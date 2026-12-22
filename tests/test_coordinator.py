"""Comprehensive unit tests for MatrixAudioPoolCoordinator, entity, setup, and diagnostics."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

from homeassistant.components.media_player import MediaPlayerState
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest

from custom_components.matrix_audio_pool import (
    async_setup_entry,
    async_unload_entry,
)
from custom_components.matrix_audio_pool.const import (
    CONF_IDLE_TIMEOUT,
    CONF_QUIET_HOUR_END,
    CONF_QUIET_HOUR_START,
    CONF_QUIET_HOURS_ENABLED,
    CONF_RECLAIM_WHEN_SINGLE,
    CONF_ROOMS,
    CONF_SLOTS,
    DOMAIN,
    ROUTING_SELECT_SOURCE,
    ROUTING_TRIAD_AMS,
)
from custom_components.matrix_audio_pool.coordinator import MatrixAudioPoolCoordinator
from custom_components.matrix_audio_pool.diagnostics import async_get_config_entry_diagnostics
from custom_components.matrix_audio_pool.media_player import MatrixRoomMediaPlayer


def _slot_dict(
    slot_id: str,
    decoder: str,
    *,
    routing_mode: str = ROUTING_SELECT_SOURCE,
    source_name: str = "",
    input_channel: int | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "slot_id": slot_id,
        "name": f"Slot {slot_id}",
        "decoder_entity": decoder,
        "routing_mode": routing_mode,
        "source_name": source_name or f"Source {slot_id}",
        "enabled": enabled,
    }
    if input_channel is not None:
        out["input_channel"] = input_channel
    return out


def _room_dict(
    room_id: str,
    zones: list[str],
    *,
    name: str | None = None,
    wake_vol_day: float = 0.25,
    wake_vol_night: float = 0.16,
    max_vol: float = 0.70,
    avr_entity: str | None = None,
    avr_source: str | None = None,
    avr_matrix_unity: bool = True,
    avr_wake_trigger_day: float = 0.42,
    avr_wake_trigger_night: float = 0.28,
    avr_wake_timeout_s: float = 2.0,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "room_id": room_id,
        "name": name or room_id.replace("_", " ").title(),
        "matrix_zones": zones,
        "wake_vol_day": wake_vol_day,
        "wake_vol_night": wake_vol_night,
        "max_vol": max_vol,
    }
    if avr_entity:
        out["avr_entity"] = avr_entity
        out["avr_source"] = avr_source or "CD"
        out["avr_matrix_unity"] = avr_matrix_unity
        out["avr_wake_trigger_day"] = avr_wake_trigger_day
        out["avr_wake_trigger_night"] = avr_wake_trigger_night
        out["avr_wake_timeout_s"] = avr_wake_timeout_s
    return out


def _set_daytime(monkeypatch: pytest.MonkeyPatch, hour: int = 14) -> None:
    import custom_components.matrix_audio_pool.coordinator as coord_mod

    monkeypatch.setattr(coord_mod.dt_util, "now", lambda: datetime(2026, 6, 15, hour, 0, tzinfo=UTC))


async def _make_coordinator(
    hass: Any,
    slots: list[dict[str, Any]],
    rooms: list[dict[str, Any]],
    *,
    idle_timeout_minutes: float = 10,
    reclaim_when_single: bool = True,
    quiet_hours_enabled: bool = True,
    quiet_hour_start: int = 22,
    quiet_hour_end: int = 7,
) -> MatrixAudioPoolCoordinator:
    entry = ConfigEntry(
        entry_id="test_entry",
        title="Home Audio Matrix",
        data={"name": "Home Audio Matrix"},
        options={
            CONF_IDLE_TIMEOUT: idle_timeout_minutes,
            CONF_RECLAIM_WHEN_SINGLE: reclaim_when_single,
            CONF_QUIET_HOURS_ENABLED: quiet_hours_enabled,
            CONF_QUIET_HOUR_START: quiet_hour_start,
            CONF_QUIET_HOUR_END: quiet_hour_end,
            CONF_SLOTS: slots,
            CONF_ROOMS: rooms,
        },
    )
    coord = MatrixAudioPoolCoordinator(hass, entry)
    for r in coord.rooms:
        coord.register_entity(r.room_id, f"media_player.{r.room_id}")
    await coord.async_start()
    return coord


# ---------------------------------------------------------------------------
# 1. Dynamic slot leasing across multiple rooms
# ---------------------------------------------------------------------------


async def test_dynamic_leasing_two_independent_streams(hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.dec_2", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_kitchen", MediaPlayerState.OFF)
    hass.states.async_set("media_player.z_office", MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1", source_name="Streamer 1"),
            _slot_dict("s2", "media_player.dec_2", source_name="Streamer 2"),
        ],
        rooms=[
            _room_dict("kitchen", ["media_player.z_kitchen"]),
            _room_dict("office", ["media_player.z_office"]),
        ],
    )
    try:
        await coord.async_play_media(
            "kitchen",
            "music",
            "http://stream/a",
            {"metadata": {"title": "Track A", "artist": "Artist A", "duration": 180}},
        )
        await coord.async_play_media(
            "office",
            "music",
            "http://stream/b",
            {"metadata": {"title": "Track B", "artist": "Artist B", "duration": 210}},
        )

        slot_k = coord.slot_for_room("kitchen")
        slot_o = coord.slot_for_room("office")
        assert slot_k is not None and slot_o is not None
        assert slot_k is not slot_o
        assert slot_k.spec.slot_id == "s1"
        assert slot_o.spec.slot_id == "s2"
        assert slot_k.media_title == "Track A"
        assert slot_o.media_title == "Track B"
        assert coord.get_room_state("kitchen") == MediaPlayerState.PLAYING
        assert coord.get_room_state("office") == MediaPlayerState.PLAYING
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 2. Pool exhaustion: follower NOT detached when all slots actively playing
# ---------------------------------------------------------------------------


async def test_pool_exhaustion_preserves_follower_membership(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    for dec in ("media_player.dec_1", "media_player.dec_2"):
        hass.states.async_set(dec, MediaPlayerState.IDLE, {"volume_level": 1.0})
    for z in ("media_player.z_a", "media_player.z_b", "media_player.z_c"):
        hass.states.async_set(z, MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1"),
            _slot_dict("s2", "media_player.dec_2"),
        ],
        rooms=[
            _room_dict("room_a", ["media_player.z_a"]),
            _room_dict("room_b", ["media_player.z_b"]),
            _room_dict("room_c", ["media_player.z_c"]),
        ],
    )
    try:
        await coord.async_play_media("room_a", "music", "http://a")
        await coord.async_join("room_a", ["media_player.room_b"])
        await coord.async_play_media("room_c", "music", "http://c")

        assert coord.slot_for_room("room_b") is coord.slot_for_room("room_a")
        calls_before = len(hass.services.calls)

        # Follower room_b tries to start an independent stream when 2/2 slots are actively playing
        with pytest.raises(HomeAssistantError, match="All 2 active stream slots are in use"):
            await coord.async_play_media("room_b", "music", "http://b")

        # Follower MUST remain intact on room_a's slot with zero hardware calls emitted!
        slot_a = coord.slot_for_room("room_a")
        assert slot_a is not None
        assert slot_a.members == ["room_a", "room_b"]
        assert len(hass.services.calls) == calls_before
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 3. Idle/paused slot reclamation & single-slot seamless handover
# ---------------------------------------------------------------------------


async def test_reclaim_prefers_oldest_idle_available_slot(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    hass.states.async_set("media_player.dec_1", "unavailable")
    hass.states.async_set("media_player.dec_2", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.dec_3", MediaPlayerState.IDLE, {"volume_level": 1.0})
    for z in ("media_player.z_1", "media_player.z_2", "media_player.z_3", "media_player.z_4"):
        hass.states.async_set(z, MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1"),
            _slot_dict("s2", "media_player.dec_2"),
            _slot_dict("s3", "media_player.dec_3"),
        ],
        rooms=[
            _room_dict("r1", ["media_player.z_1"]),
            _room_dict("r2", ["media_player.z_2"]),
            _room_dict("r3", ["media_player.z_3"]),
            _room_dict("r4", ["media_player.z_4"]),
        ],
    )
    try:
        # Manually populate all 3 slots as paused/idle with different ages
        coord.slots[0].members = ["r1"]
        coord.slots[0].playback_state = MediaPlayerState.PAUSED
        coord.slots[0].last_activity = 10.0  # oldest, but decoder unavailable!

        coord.slots[1].members = ["r2"]
        coord.slots[1].playback_state = MediaPlayerState.PAUSED
        coord.slots[1].last_activity = 30.0  # newer available

        coord.slots[2].members = ["r3"]
        coord.slots[2].playback_state = MediaPlayerState.IDLE
        coord.slots[2].last_activity = 20.0  # oldest available!

        await coord.async_play_media("r4", "music", "http://track")
        assert coord.slot_for_room("r4") is coord.slots[2]
        assert coord.slot_for_room("r3") is None
        # Old member r3 was turned off
        assert any(
            d == "media_player" and s == "turn_off" and data.get("entity_id") == ["media_player.z_3"]
            for d, s, data in hass.services.calls
        )
    finally:
        await coord.async_stop()


async def test_single_slot_handover_when_enabled_vs_disabled(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_1", MediaPlayerState.OFF)
    hass.states.async_set("media_player.z_2", MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1")],
        rooms=[
            _room_dict("r1", ["media_player.z_1"]),
            _room_dict("r2", ["media_player.z_2"]),
        ],
        reclaim_when_single=True,
    )
    try:
        await coord.async_play_media("r1", "music", "http://1")
        await coord.async_play_media("r2", "music", "http://2")
        assert coord.slot_for_room("r1") is None
        assert coord.slot_for_room("r2") is coord.slots[0]

        # Now disable single-slot reclaim: playing in r1 must fail while r2 is playing
        coord.reclaim_when_single = False
        with pytest.raises(HomeAssistantError):
            await coord.async_play_media("r1", "music", "http://3")
        assert coord.slot_for_room("r2") is coord.slots[0]
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 4. Standby async_turn_on (ZERO stream leased; MA pre-join works when full!)
# ---------------------------------------------------------------------------


async def test_standby_turn_on_allows_join_when_pool_100_percent_busy(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    for dec in ("media_player.dec_1", "media_player.dec_2"):
        hass.states.async_set(dec, MediaPlayerState.IDLE, {"volume_level": 1.0})
    for z in ("media_player.z_1", "media_player.z_2", "media_player.z_3"):
        hass.states.async_set(z, MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1"),
            _slot_dict("s2", "media_player.dec_2"),
        ],
        rooms=[
            _room_dict("r1", ["media_player.z_1"]),
            _room_dict("r2", ["media_player.z_2"]),
            _room_dict("r3", ["media_player.z_3"]),
        ],
    )
    try:
        await coord.async_play_media("r1", "music", "http://1")
        await coord.async_play_media("r2", "music", "http://2")

        # 2/2 slots actively playing -> MA calls turn_on(r3) BEFORE join(r1, [r3])
        await coord.async_turn_on("r3")
        assert coord.get_room_state("r3") == MediaPlayerState.IDLE
        assert coord.slot_for_room("r3") is None  # Zero stream leased!

        # Now join r3 into r1's playing session
        await coord.async_join("r1", ["media_player.r3"])
        assert coord.slot_for_room("r3") is coord.slot_for_room("r1")
        assert coord.get_room_state("r3") == MediaPlayerState.PLAYING
        assert "r3" not in coord._standby_rooms

        # Turning off a standby-only room resets cleanly without HW calls
        await coord.async_turn_off("r3")
        calls_before = len(hass.services.calls)
        await coord.async_turn_on("r3")
        assert coord.get_room_state("r3") == MediaPlayerState.IDLE
        await coord.async_turn_off("r3")
        assert coord.get_room_state("r3") == MediaPlayerState.OFF
        assert len(hass.services.calls) == calls_before
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 5. Grouping (join/unjoin), follower stop ignored, leader promotion
# ---------------------------------------------------------------------------


async def test_grouping_0ms_reuse_follower_stop_solo_unjoin_and_leader_promotion(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    for z in ("media_player.z_1", "media_player.z_2", "media_player.z_3"):
        hass.states.async_set(z, MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1")],
        rooms=[
            _room_dict("r1", ["media_player.z_1"]),
            _room_dict("r2", ["media_player.z_2"]),
            _room_dict("r3", ["media_player.z_3"]),
        ],
    )
    try:
        await coord.async_play_media("r1", "music", "http://stream")
        play_calls_before = sum(1 for _, s, _ in hass.services.calls if s == "play_media")

        # Solo unjoin is a no-op
        await coord.async_unjoin("r1")
        assert coord.slot_for_room("r1") is coord.slots[0]

        # Join r2 and r3 onto r1: NO second play_media call (0ms stream reuse!)
        await coord.async_join("r1", ["media_player.r2", "media_player.r3"])
        play_calls_after = sum(1 for _, s, _ in hass.services.calls if s == "play_media")
        assert play_calls_after == play_calls_before
        assert coord.get_group_members("r1") == [
            "media_player.r1",
            "media_player.r2",
            "media_player.r3",
        ]

        # Follower media_stop is ignored
        stop_calls_before = sum(1 for _, s, _ in hass.services.calls if s == "media_stop")
        await coord.async_media_stop("r2")
        assert sum(1 for _, s, _ in hass.services.calls if s == "media_stop") == stop_calls_before
        assert coord.get_room_state("r1") == MediaPlayerState.PLAYING

        # Unjoin follower r3 detaches only r3, keeps r1 & r2 playing
        await coord.async_unjoin("r3")
        assert coord.slot_for_room("r3") is None
        assert coord.slots[0].members == ["r1", "r2"]

        # Leader turn_off promotes r2 WITHOUT stopping decoder
        await coord.async_turn_off("r1")
        assert coord.slots[0].leader == "r2"
        assert sum(1 for _, s, _ in hass.services.calls if s == "media_stop") == stop_calls_before

        # Last room turn_off stops decoder & frees slot
        await coord.async_turn_off("r2")
        assert coord.slots[0].is_free
        assert sum(1 for _, s, _ in hass.services.calls if s == "media_stop") == stop_calls_before + 1
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 6. Twin / multi-output room + half-off wake + optimistic hold & error reset
# ---------------------------------------------------------------------------


async def test_twin_zone_half_off_wake_and_optimistic_hold(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    # Half-off twin: left is already ON & routed at 0.33, right is OFF!
    hass.states.async_set(
        "media_player.z_patio_l",
        MediaPlayerState.ON,
        {"source": "Streamer 1", "volume_level": 0.33, "is_volume_muted": False},
    )
    hass.states.async_set("media_player.z_patio_r", MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[_room_dict("patio", ["media_player.z_patio_l", "media_player.z_patio_r"], max_vol=0.7)],
    )
    try:
        await coord.async_play_media("patio", "music", "http://patio")

        # Only the OFF zone (z_patio_r) was muted, staged to partner volume 0.33, routed, and unmuted!
        mute_calls = [
            (data["entity_id"], data["is_volume_muted"])
            for _, s, data in hass.services.calls
            if s == "volume_mute"
        ]
        assert (["media_player.z_patio_r"], True) in mute_calls
        assert (["media_player.z_patio_r"], False) in mute_calls
        assert not any("media_player.z_patio_l" in eids for eids, _ in mute_calls)

        # Optimistic volume/mute hold: write 0.45 + mute True while hardware still reports 0.33 / False
        await coord.async_set_volume_level("patio", 0.45)
        await coord.async_mute_volume("patio", True)
        assert coord.get_room_volume("patio") == 0.45
        assert coord.get_room_muted("patio") is True

        # Clamping above max_vol
        await coord.async_set_volume_level("patio", 0.99)
        assert coord.get_room_volume("patio") == 0.70

        # Exception during volume_set / volume_mute resets optimistic hold and restores previous value!
        def _fail_hw(domain: str, service: str, data: dict[str, Any]) -> None:
            if service in ("volume_set", "volume_mute"):
                raise RuntimeError("matrix offline")

        hass.services.handler = _fail_hw
        with pytest.raises(RuntimeError, match="matrix offline"):
            await coord.async_set_volume_level("patio", 0.12)
        assert coord._opt_vol_until["patio"] == 0.0
        assert coord.get_room_volume("patio") == 0.33  # immediately reads live HW again!

        with pytest.raises(RuntimeError, match="matrix offline"):
            await coord.async_mute_volume("patio", False)
        assert coord._opt_mute_until["patio"] == 0.0
        assert coord.get_room_muted("patio") is False
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 7. External AVR room: busy guard, fail-closed wake order, CEC retry, leave
# ---------------------------------------------------------------------------


async def test_avr_busy_guard_blocks_play_skips_join_ignores_vol_never_powers_off(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_kitchen", MediaPlayerState.OFF)
    hass.states.async_set("media_player.z_avr_lineout", MediaPlayerState.OFF)
    # AVR is ON watching Game Console (NOT music source "CBL/SAT")
    hass.states.async_set(
        "media_player.living_avr",
        MediaPlayerState.ON,
        {"source": "GAME", "volume_level": 0.45},
    )

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[
            _room_dict("kitchen", ["media_player.z_kitchen"]),
            _room_dict(
                "living_room",
                ["media_player.z_avr_lineout"],
                avr_entity="media_player.living_avr",
                avr_source="CBL/SAT",
                wake_vol_day=0.36,
                max_vol=0.55,
            ),
        ],
    )
    try:
        with pytest.raises(HomeAssistantError, match="busy on another source"):
            await coord.async_play_media("living_room", "music", "http://1")

        with pytest.raises(HomeAssistantError, match="busy on another source"):
            await coord.async_turn_on("living_room")

        # Join from kitchen skips living_room without error
        await coord.async_play_media("kitchen", "music", "http://1")
        await coord.async_join("kitchen", ["media_player.living_room"])
        assert coord.slot_for_room("living_room") is None

        # Even if living_room were somehow leased, vol/mute/disconnect must NOT touch AVR on GAME
        coord.slots[0].members.append("living_room")
        calls_before = len(hass.services.calls)
        await coord.async_set_volume_level("living_room", 0.20)
        await coord.async_mute_volume("living_room", True)
        assert not any(
            data.get("entity_id") == "media_player.living_avr"
            for _, _, data in hass.services.calls[calls_before:]
        )

        await coord.async_turn_off("living_room")
        assert not any(
            s == "turn_off" and data.get("entity_id") == "media_player.living_avr"
            for _, s, data in hass.services.calls
        )
    finally:
        await coord.async_stop()


async def test_avr_fail_closed_wake_sequence_and_cec_retry(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_avr_lineout", MediaPlayerState.OFF)
    hass.states.async_set("media_player.living_avr", MediaPlayerState.OFF)

    # Simulate AVR waking with volume_level=None first (fail-closed!), and CEC fighting first select_source
    select_attempts = 0

    def _hw_sim(domain: str, service: str, data: dict[str, Any]) -> None:
        nonlocal select_attempts
        if data.get("entity_id") == "media_player.living_avr":
            if service == "turn_on":
                # AVR wakes ON, muted, with volume_level=None (simulates timeout / slow telemetry!)
                hass.states.async_set(
                    "media_player.living_avr",
                    MediaPlayerState.ON,
                    {"source": "TV", "volume_level": None, "is_volume_muted": True},
                )
            elif service == "select_source":
                select_attempts += 1
                if select_attempts == 1:
                    # HDMI-CEC steals source back to TV on first attempt
                    hass.states.async_set(
                        "media_player.living_avr",
                        MediaPlayerState.ON,
                        {"source": "TV", "volume_level": 0.65, "is_volume_muted": True},
                    )
                else:
                    # Second attempt sticks on CBL/SAT, restoring high per-input volume 0.50!
                    hass.states.async_set(
                        "media_player.living_avr",
                        MediaPlayerState.ON,
                        {"source": "CBL/SAT", "volume_level": 0.50, "is_volume_muted": True},
                    )

    hass.services.handler = _hw_sim

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[
            _room_dict(
                "living_room",
                ["media_player.z_avr_lineout"],
                avr_entity="media_player.living_avr",
                avr_source="CBL/SAT",
                avr_matrix_unity=True,
                wake_vol_day=0.36,
                max_vol=0.55,
                avr_wake_trigger_day=0.42,
                avr_wake_timeout_s=0.01,  # exits poll quickly with volume_level=None!
            )
        ],
    )
    try:
        await coord.async_play_media("living_room", "music", "http://stream")

        # Extract ordered sequence of calls touching matrix lineout & AVR
        seq = [
            (service, data.get("entity_id"), data.get("volume_level"), data.get("is_volume_muted"), data.get("source"))
            for _, service, data in hass.services.calls
            if data.get("entity_id") in (["media_player.z_avr_lineout"], "media_player.living_avr")
        ]

        # 1) Matrix lineout muted BEFORE AVR turn_on
        idx_mute_matrix = seq.index(("volume_mute", ["media_player.z_avr_lineout"], None, True, None))
        idx_avr_on = seq.index(("turn_on", "media_player.living_avr", None, None, None))
        # 2) Fail-closed volume_set(0.36) on AVR BEFORE first select_source
        idx_first_cap = seq.index(("volume_set", "media_player.living_avr", 0.36, None, None))
        idx_first_src = seq.index(("select_source", "media_player.living_avr", None, None, "CBL/SAT"))
        # 3) Matrix lineout locked to 1.0 unity & unmuted AFTER source + re-cap
        idx_unity = seq.index(("volume_set", ["media_player.z_avr_lineout"], 1.0, None, None))
        idx_unmute_matrix = seq.index(("volume_mute", ["media_player.z_avr_lineout"], None, False, None))
        # 4) AVR unmuted LAST
        idx_unmute_avr = seq.index(("volume_mute", "media_player.living_avr", None, False, None))

        assert select_attempts == 2
        assert idx_mute_matrix < idx_avr_on < idx_first_cap < idx_first_src < idx_unity < idx_unmute_matrix < idx_unmute_avr
        # Cap happened twice: once fail-closed on None, once after select_source restored 0.50 > 0.42
        cap_count = sum(1 for item in seq if item == ("volume_set", "media_player.living_avr", 0.36, None, None))
        assert cap_count == 2
    finally:
        await coord.async_stop()


async def test_avr_external_leave_detaches_room_and_ignores_unavailable(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import custom_components.matrix_audio_pool.coordinator as coord_mod

    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(coord_mod, "AVR_EXTERNAL_LEAVE_DEBOUNCE_S", 0.02)

    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_avr_lineout", MediaPlayerState.ON)
    hass.states.async_set(
        "media_player.living_avr",
        MediaPlayerState.ON,
        {"source": "CBL/SAT", "volume_level": 0.30, "is_volume_muted": False},
    )

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[
            _room_dict(
                "living_room",
                ["media_player.z_avr_lineout"],
                avr_entity="media_player.living_avr",
                avr_source="CBL/SAT",
            )
        ],
    )
    try:
        await coord.async_play_media("living_room", "music", "http://stream")
        # Clear waking window so external-leave path is live
        coord._avr_waking_until["living_room"] = 0.0

        # Transient unavailable MUST be ignored
        hass.states.async_set("media_player.living_avr", "unavailable")
        await asyncio.sleep(0.05)
        assert coord.slot_for_room("living_room") is not None

        # User switches AVR remote to TV -> debounced detach (and does NOT power off AVR!)
        hass.states.async_set(
            "media_player.living_avr",
            MediaPlayerState.ON,
            {"source": "TV", "volume_level": 0.30},
        )
        # Wait on real event loop briefly without patched sleep
        await asyncio.Event().wait() if False else None
        # Flush the 0.02s call_later timer cleanly using a real sleep reference
        real_sleep = asyncio.sleep
        monkeypatch.undo()
        await asyncio.sleep(0.08)
        assert coord.slot_for_room("living_room") is None
        assert not any(
            s == "turn_off" and data.get("entity_id") == "media_player.living_avr"
            for _, s, data in hass.services.calls
        )
        _ = real_sleep
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 8. Stale unlocked op guards (_stop_decoder_if_seq, _route_room_hw, _disconnect_room_hw)
# ---------------------------------------------------------------------------


async def test_stale_unlocked_op_guards_prevent_stomps(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.dec_2", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_1", MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1"),
            _slot_dict("s2", "media_player.dec_2"),
        ],
        rooms=[_room_dict("r1", ["media_player.z_1"])],
    )
    try:
        await coord.async_play_media("r1", "music", "http://stream")
        slot1 = coord.slots[0]
        stale_seq = slot1.session_seq - 1
        calls_before = len(hass.services.calls)

        # 1) _stop_decoder_if_seq skips stale seq
        await coord._stop_decoder_if_seq(slot1, stale_seq)
        # 2) _route_room_hw skips routing for a different slot spec (s2 instead of active s1)
        await coord._route_room_hw(coord.rooms_by_id["r1"], coord.slots[1].spec)
        # 3) _disconnect_room_hw skips disconnecting a freshly re-leased room
        await coord._disconnect_room_hw(coord.rooms_by_id["r1"], power_off_avr=True)

        assert len(hass.services.calls) == calls_before
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 9. Both routing modes (select_source & triad_ams) + quiet hours windows
# ---------------------------------------------------------------------------


async def test_routing_modes_and_quiet_hours_variants(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.dec_2", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_1", MediaPlayerState.OFF)
    hass.states.async_set("media_player.z_2", MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict(
                "s1",
                "media_player.dec_1",
                routing_mode=ROUTING_SELECT_SOURCE,
                source_name="Rack Input 1",
            ),
            _slot_dict(
                "s2",
                "media_player.dec_2",
                routing_mode=ROUTING_TRIAD_AMS,
                input_channel=9,
            ),
        ],
        rooms=[
            _room_dict("r1", ["media_player.z_1"], wake_vol_day=0.30, wake_vol_night=0.14),
            _room_dict("r2", ["media_player.z_2"], wake_vol_day=0.30, wake_vol_night=0.14),
        ],
        quiet_hours_enabled=True,
        quiet_hour_start=22,
        quiet_hour_end=7,
    )
    try:
        # Quiet hours wrap-around (22..7)
        _set_daytime(monkeypatch, 23)
        assert coord._is_quiet_hours() is True
        _set_daytime(monkeypatch, 3)
        assert coord._is_quiet_hours() is True
        _set_daytime(monkeypatch, 7)
        assert coord._is_quiet_hours() is False

        # Same-day window (1..6)
        coord.quiet_hour_start = 1
        coord.quiet_hour_end = 6
        _set_daytime(monkeypatch, 0)
        assert coord._is_quiet_hours() is False
        _set_daytime(monkeypatch, 3)
        assert coord._is_quiet_hours() is True
        _set_daytime(monkeypatch, 6)
        assert coord._is_quiet_hours() is False

        # Equal start == end -> False
        coord.quiet_hour_start = 22
        coord.quiet_hour_end = 22
        _set_daytime(monkeypatch, 22)
        assert coord._is_quiet_hours() is False

        # Restore wrap-around quiet hours at 23:00 -> night wake_vol 0.14!
        coord.quiet_hour_start = 22
        coord.quiet_hour_end = 7
        _set_daytime(monkeypatch, 23)

        await coord.async_play_media("r1", "music", "http://1")
        await coord.async_play_media("r2", "music", "http://2")

        # Slot 1 used select_source routing with night volume 0.14
        assert any(
            d == "media_player"
            and s == "select_source"
            and data == {"entity_id": ["media_player.z_1"], "source": "Rack Input 1"}
            for d, s, data in hass.services.calls
        )
        assert coord.get_room_volume("r1") == 0.14

        # Slot 2 used triad_ams.turn_on_with_source routing
        assert any(
            d == "triad_ams"
            and s == "turn_on_with_source"
            and data == {
                "entity_id": ["media_player.z_2"],
                "input_entity_id": "media_player.dec_2",
            }
            for d, s, data in hass.services.calls
        )
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# 10. Grace reconciliation, UNAVAILABLE, idle timer stability, metadata clear, rollback
# ---------------------------------------------------------------------------


async def test_grace_reconciliation_unavailable_idle_timer_and_metadata_clear(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import custom_components.matrix_audio_pool.coordinator as coord_mod

    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(coord_mod, "DECODER_START_GRACE_S", 0.02)

    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_1", MediaPlayerState.ON, {"source": "Source s1"})

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1")],
        rooms=[_room_dict("r1", ["media_player.z_1"])],
        idle_timeout_minutes=5,
    )
    try:
        await coord.async_play_media(
            "r1",
            "music",
            "http://track1",
            {"metadata": {"title": "Old Title", "artist": "Old Artist"}},
        )
        slot = coord.slots[0]
        assert slot.media_title == "Old Title"

        # Playing new track without metadata MUST clear stale metadata!
        await coord.async_play_media("r1", "music", "http://track2")
        assert slot.media_title is None
        assert slot.media_artist is None

        # Inside grace window, decoder IDLE is absorbed (stays PLAYING)
        hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE)
        assert slot.playback_state == MediaPlayerState.PLAYING

        # After grace expires without decoder entering PLAYING, reconciliation sets IDLE & arms timer
        await asyncio.sleep(0.6)
        assert slot.playback_state == MediaPlayerState.IDLE
        first_timer = slot.idle_timer
        assert first_timer is not None

        # Attribute-only update while still IDLE MUST NOT reset the idle timer handle!
        hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"media_position": 42})
        assert slot.idle_timer is first_timer
        assert slot.media_position == 42.0

        # Decoder enters PLAYING -> cancels idle timer; then UNAVAILABLE -> transitions to IDLE
        hass.states.async_set("media_player.dec_1", MediaPlayerState.PLAYING)
        assert slot.playback_state == MediaPlayerState.PLAYING
        assert slot.idle_timer is None

        hass.states.async_set("media_player.dec_1", "unavailable")
        assert slot.playback_state == MediaPlayerState.IDLE
        assert slot.idle_timer is not None
    finally:
        await coord.async_stop()


async def test_play_media_rollback_on_routing_failure(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_1", MediaPlayerState.OFF)

    def _fail_route(domain: str, service: str, data: dict[str, Any]) -> None:
        if service == "select_source":
            raise RuntimeError("matrix routing failed")

    hass.services.handler = _fail_route

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[_room_dict("r1", ["media_player.z_1"])],
    )
    try:
        with pytest.raises(RuntimeError, match="matrix routing failed"):
            await coord.async_play_media("r1", "music", "http://stream")

        # Fresh lease MUST be rolled back cleanly and slot returned to free!
        assert coord.slots[0].is_free
        assert coord.get_room_state("r1") == MediaPlayerState.OFF
    finally:
        await coord.async_stop()


# ---------------------------------------------------------------------------
# Bonus: MediaPlayer entity, Diagnostics, and Stale Entity/Device Cleanup
# ---------------------------------------------------------------------------


async def test_entity_diagnostics_and_stale_registry_cleanup(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_1", MediaPlayerState.OFF)

    entry = ConfigEntry(
        entry_id="hub_42",
        title="Main Matrix",
        data={"name": "Main Matrix"},
        options={
            CONF_SLOTS: [_slot_dict("s1", "media_player.dec_1", source_name="In 1", input_channel=1)],
            CONF_ROOMS: [_room_dict("kitchen", ["media_player.z_1"])],
        },
    )

    # Pre-populate entity & device registries with one valid room and one stale deleted room
    ent_reg = er.async_get(hass)
    ent_reg.entities["media_player.kitchen"] = er.FakeEntityEntry(
        entity_id="media_player.kitchen", unique_id="hub_42_kitchen", config_entry_id="hub_42"
    )
    ent_reg.entities["media_player.old_room"] = er.FakeEntityEntry(
        entity_id="media_player.old_room", unique_id="hub_42_old_room", config_entry_id="hub_42"
    )
    dev_reg = dr.async_get(hass)
    dev_reg.devices["dev_valid"] = dr.FakeDevice(
        id="dev_valid", identifiers={(DOMAIN, "hub_42_kitchen")}, config_entries={"hub_42"}
    )
    dev_reg.devices["dev_stale"] = dr.FakeDevice(
        id="dev_stale", identifiers={(DOMAIN, "hub_42_old_room")}, config_entries={"hub_42"}
    )

    assert await async_setup_entry(hass, entry) is True
    assert "media_player.kitchen" in ent_reg.entities
    assert "media_player.old_room" not in ent_reg.entities
    assert "dev_valid" in dev_reg.devices
    assert "dev_stale" not in dev_reg.devices

    coord: MatrixAudioPoolCoordinator = entry.runtime_data
    player = MatrixRoomMediaPlayer(coord, entry.entry_id, coord.rooms[0])
    player.entity_id = "media_player.kitchen"
    await player.async_added_to_hass()

    await player.async_play_media(
        "music",
        "http://track",
        extra={
            "metadata": {
                "title": "Song",
                "artist": "Band",
                "album": "LP",
                "duration": 245.8,
                "imageUrl": "http://art/1.jpg",
            }
        },
    )
    assert player.state == MediaPlayerState.PLAYING
    assert player.media_title == "Song"
    assert player.media_duration == 245
    assert player.media_position == 0
    assert player.media_image_url == "http://art/1.jpg"
    assert player.extra_state_attributes["pool_slot_id"] == "s1"
    assert player.extra_state_attributes["matrix_input"] == 1
    assert player.extra_state_attributes["matrix_source"] == "In 1"

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["runtime"]["slots"][0]["leader"] == "kitchen"
    assert diag["runtime"]["rooms"][0]["entity_id"] == "media_player.kitchen"

    await player.async_will_remove_from_hass()
    assert await async_unload_entry(hass, entry) is True


async def test_multiple_avr_rooms_and_idle_timeout_release(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.dec_2", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_avr1", MediaPlayerState.ON, {"source": "Source s1"})
    hass.states.async_set("media_player.z_avr2", MediaPlayerState.ON, {"source": "Source s2"})
    hass.states.async_set(
        "media_player.avr_1",
        MediaPlayerState.ON,
        {"source": "CD", "volume_level": 0.30, "is_volume_muted": False},
    )
    hass.states.async_set(
        "media_player.avr_2",
        MediaPlayerState.ON,
        {"source": "AUX", "volume_level": 0.30, "is_volume_muted": False},
    )

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1"),
            _slot_dict("s2", "media_player.dec_2"),
        ],
        rooms=[
            _room_dict(
                "living_room",
                ["media_player.z_avr1"],
                avr_entity="media_player.avr_1",
                avr_source="CD",
            ),
            _room_dict(
                "media_room",
                ["media_player.z_avr2"],
                avr_entity="media_player.avr_2",
                avr_source="AUX",
            ),
        ],
        idle_timeout_minutes=0.001,  # 0.06s idle release
    )
    try:
        await coord.async_play_media("living_room", "music", "http://1")
        await coord.async_play_media("media_room", "music", "http://2")
        assert coord.slot_for_room("living_room") is not None
        assert coord.slot_for_room("media_room") is not None

        # Pause only living_room -> its idle timer fires and releases slot s1, leaving media_room untouched
        await coord.async_media_pause("living_room")
        await asyncio.sleep(0.15)
        assert coord.slot_for_room("living_room") is None
        assert coord.slot_for_room("media_room") is not None
        assert coord.get_room_state("media_room") == MediaPlayerState.PLAYING
    finally:
        await coord.async_stop()


async def test_no_enabled_slots_raises_error(hass: Any) -> None:
    coord = await _make_coordinator(
        hass,
        slots=[],
        rooms=[_room_dict("kitchen", ["media_player.z_1"])],
    )
    try:
        with pytest.raises(HomeAssistantError, match="No enabled stream slots"):
            await coord.async_play_media("kitchen", "music", "http://1")
    finally:
        await coord.async_stop()


async def test_startup_hardware_reconciliation(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)

    # Slot 1: actively playing decoder with metadata, kitchen + office routed to Streamer 1
    hass.states.async_set(
        "media_player.dec_1",
        MediaPlayerState.PLAYING,
        {
            "media_title": "Live Track",
            "media_artist": "Live Band",
            "media_album_name": "Live Album",
            "media_duration": 200,
            "entity_picture": "/api/art/live.jpg",
        },
    )
    hass.states.async_set("media_player.z_kitchen", MediaPlayerState.ON, {"source": "Streamer 1"})
    hass.states.async_set("media_player.z_office", MediaPlayerState.ON, {"source": "Streamer 1"})

    # Slot 2: idle decoder, patio routed to Streamer 2 (orphaned idle zone -> should arm idle timer)
    hass.states.async_set("media_player.dec_2", MediaPlayerState.IDLE)
    hass.states.async_set("media_player.z_patio", MediaPlayerState.ON, {"source": "Streamer 2"})

    # TV-busy AVR room whose matrix lineout happens to be ON on Streamer 1 -> MUST be skipped!
    hass.states.async_set("media_player.z_avr", MediaPlayerState.ON, {"source": "Streamer 1"})
    hass.states.async_set(
        "media_player.living_avr",
        MediaPlayerState.ON,
        {"source": "TV", "volume_level": 0.40},
    )

    coord = await _make_coordinator(
        hass,
        slots=[
            _slot_dict("s1", "media_player.dec_1", source_name="Streamer 1"),
            _slot_dict("s2", "media_player.dec_2", source_name="Streamer 2"),
        ],
        rooms=[
            _room_dict("kitchen", ["media_player.z_kitchen"]),
            _room_dict("office", ["media_player.z_office"]),
            _room_dict("patio", ["media_player.z_patio"]),
            _room_dict(
                "living_room",
                ["media_player.z_avr"],
                avr_entity="media_player.living_avr",
                avr_source="CBL/SAT",
            ),
        ],
    )
    try:
        # Slot 1 reconciled as PLAYING with kitchen & office (NOT TV-busy living_room)
        s1 = coord.slots[0]
        assert s1.members == ["kitchen", "office"]
        assert s1.playback_state == MediaPlayerState.PLAYING
        assert s1.decoder_seen_playing is True
        assert s1.idle_timer is None
        assert s1.media_title == "Live Track"
        assert s1.media_artist == "Live Band"
        assert s1.media_image_url == "/api/art/live.jpg"
        assert coord.slot_for_room("living_room") is None

        # Slot 2 reconciled as IDLE with idle timer armed so orphaned zone auto-offs
        s2 = coord.slots[1]
        assert s2.members == ["patio"]
        assert s2.playback_state == MediaPlayerState.IDLE
        assert s2.idle_timer is not None
    finally:
        await coord.async_stop()


async def test_avr_cap_never_raises_volume_when_wake_vol_exceeds_trigger(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components.matrix_audio_pool.const import RoomSpec

    _set_daytime(monkeypatch, 14)

    # 1) RoomSpec.from_dict raises avr_wake_trigger_* to at least wake_vol_*
    spec_from_dict = RoomSpec.from_dict(
        _room_dict(
            "lr",
            ["media_player.z_avr"],
            wake_vol_day=0.40,
            wake_vol_night=0.30,
            max_vol=0.60,
            avr_entity="media_player.living_avr",
            avr_source="CD",
            avr_wake_trigger_day=0.20,
            avr_wake_trigger_night=0.15,
        )
    )
    assert spec_from_dict.avr_wake_trigger_day == 0.40
    assert spec_from_dict.avr_wake_trigger_night == 0.30

    # 2) Even if RoomSpec is constructed directly with trigger < wake_vol, _cap_avr_volume_hw never raises volume!
    hass.states.async_set(
        "media_player.living_avr",
        MediaPlayerState.ON,
        {"source": "CD", "volume_level": 0.30},
    )
    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1")],
        rooms=[
            _room_dict(
                "living_room",
                ["media_player.z_avr"],
                wake_vol_day=0.40,
                max_vol=0.60,
                avr_entity="media_player.living_avr",
                avr_source="CD",
            )
        ],
    )
    try:
        direct_room = RoomSpec(
            room_id="living_room",
            name="Living Room",
            matrix_zones=("media_player.z_avr",),
            wake_vol_day=0.40,
            wake_vol_night=0.30,
            max_vol=0.60,
            avr_entity="media_player.living_avr",
            avr_source="CD",
            avr_wake_trigger_day=0.20,
            avr_wake_trigger_night=0.15,
        )
        calls_before = len(hass.services.calls)
        # Current vol 0.30 > trigger 0.20, but < targ 0.40 -> MUST NOT raise volume to 0.40!
        await coord._cap_avr_volume_hw(direct_room, settled_on_source=False)
        assert len(hass.services.calls) == calls_before
        assert coord._last_volume["living_room"] == 0.30
    finally:
        await coord.async_stop()


async def test_avr_busy_toctou_aborts_inside_room_lock(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    hass.states.async_set("media_player.z_avr", MediaPlayerState.OFF)
    hass.states.async_set("media_player.living_avr", MediaPlayerState.OFF)

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[
            _room_dict(
                "living_room",
                ["media_player.z_avr"],
                avr_entity="media_player.living_avr",
                avr_source="CBL/SAT",
            )
        ],
    )
    try:
        # Lease room while AVR was off, then AVR turns ON to TV right before _wake_avr_and_route_hw runs!
        coord.slots[0].members = ["living_room"]
        hass.states.async_set(
            "media_player.living_avr",
            MediaPlayerState.ON,
            {"source": "TV", "volume_level": 0.45},
        )
        calls_before = len(hass.services.calls)
        await coord._route_room_hw(coord.rooms_by_id["living_room"], coord.slots[0].spec)
        # Zero hardware calls emitted — AVR on TV was NOT hijacked!
        assert len(hass.services.calls) == calls_before
    finally:
        await coord.async_stop()


async def test_fail_closed_switch_zones_when_volume_is_none(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_daytime(monkeypatch, 14)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    hass.states.async_set("media_player.dec_1", MediaPlayerState.IDLE, {"volume_level": 1.0})
    # Zone is already ON on a different source, with unknown (None) volume_level!
    hass.states.async_set(
        "media_player.z_kitchen",
        MediaPlayerState.ON,
        {"source": "Other Input", "volume_level": None},
    )

    coord = await _make_coordinator(
        hass,
        slots=[_slot_dict("s1", "media_player.dec_1", source_name="Streamer 1")],
        rooms=[_room_dict("kitchen", ["media_player.z_kitchen"], max_vol=0.70)],
    )
    try:
        await coord.async_play_media("kitchen", "music", "http://stream")
        # Fail-closed: volume_set to cap_vol (min(0.55, 0.70) = 0.55) MUST precede select_source!
        zone_calls = [
            (s, data)
            for _, s, data in hass.services.calls
            if data.get("entity_id") in ("media_player.z_kitchen", ["media_player.z_kitchen"])
        ]
        vol_idx = next(
            i
            for i, (s, d) in enumerate(zone_calls)
            if s == "volume_set" and d.get("volume_level") == 0.55
        )
        src_idx = next(
            i
            for i, (s, d) in enumerate(zone_calls)
            if s == "select_source" and d.get("source") == "Streamer 1"
        )
        assert vol_idx < src_idx
    finally:
        await coord.async_stop()
