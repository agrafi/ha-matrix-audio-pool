# Matrix Audio Pool

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Validate](https://github.com/agrafi/ha-matrix-audio-pool/actions/workflows/validate.yml/badge.svg)](https://github.com/agrafi/ha-matrix-audio-pool/actions/workflows/validate.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Control4-style dynamic audio stream pool allocation for whole-home audio matrices in Home Assistant and Music Assistant.**

Expose one clean, native `media_player` per logical room — with zero-interruption multi-room grouping (`join` / `unjoin`), automatic hardware input routing, twin/multi-zone room synchronization, quiet-hours volume protection, and safe external AVR coexistence — while dynamically sharing any **N** physical audio decoders across **M** rooms.

---

## Why a Dynamic Stream Pool?

Most whole-home audio racks have **more rooms than dedicated streamer outputs** (for example, 2–4 network streamers/decoders feeding an 8-, 16-, or 24-zone audio matrix):

| Approach | Independent Rooms | Synced Grouping | Hardware Cost |
| :--- | :--- | :--- | :--- |
| **1 Shared Streamer** | Only 1 stream house-wide | Matrix-level | Lowest |
| **1 Streamer per Room** | M streams | Network sync (drift risk) | Highest |
| **Matrix Audio Pool (N decoders → M rooms)** | **Up to N simultaneous streams in any rooms** | **0 ms hardware matrix sync** | **Optimal** |

With **Matrix Audio Pool**:
- Any room that starts playback automatically leases a free decoder, routes its matrix output(s) to that decoder's input, and plays immediately.
- Starting a second independent playlist in another room automatically leases the next free decoder — no manual source switching ever.
- Joining additional rooms to a playing room routes their matrix outputs directly onto the leader's active matrix input with **zero playback interruption** and **sample-accurate hardware sync**.
- Idle or paused slots are automatically released after your configured timeout (and can be reclaimed immediately if another room needs a stream).
- Calling `turn_on` on a room enters lightweight **standby (`IDLE`)** without consuming a stream slot — allowing Music Assistant to pre-power a room and join it into an active group even when **100% of pool slots are busy playing**.

---

## Architecture

```text
                Home Assistant UI / Automations / Music Assistant
                (Spotify Connect, AirPlay, Tidal, Qobuz, Local)
                                      │
          ┌───────────────────────────┼───────────────────────────┐
          ▼                           ▼                           ▼
   media_player.kitchen      media_player.patio        media_player.living_room
   (Standard Matrix Room)    (Twin-Zone Room: 2 outs)  (Matrix Line-Out + AVR)
          └───────────────────────────┼───────────────────────────┘
                                      ▼
                    ┌───────────────────────────────────┐
                    │   Matrix Audio Pool Coordinator   │
                    │  • Dynamic N-slot stream leasing  │
                    │  • 0 ms hardware join / unjoin    │
                    │  • Per-room HW locks & safe wake  │
                    │  • Quiet hours & AVR coexistence  │
                    └─────────────────┬─────────────────┘
                                      │
              ┌───────────────────────┼───────────────────────┐
              ▼                       ▼                       ▼
     Pool Slot 1 (Input 1)   Pool Slot 2 (Input 2)   Pool Slot N (Input N)
     media_player.streamer_1 media_player.streamer_2 media_player.streamer_n
              └───────────────────────┼───────────────────────┘
                                      ▼
                    ┌───────────────────────────────────┐
                    │     Whole-Home Audio Matrix       │
                    │  (Triad AMS, Monoprice, Russound, │
                    │   Control4, Juke, HTD, Dayton...) │
                    └─┬───────────────┬───────────────┬─┘
                      ▼               ▼               ▼
                 Zone 1 (Kitchen)  Zones 2+3       Zone 4 (Line-Out)
                                   (Patio Left +    ──► External AVR
                                    Patio Right)        (TV/Console safe)
```

---

## Supported Hardware

### Audio Matrices
Works with **any** Home Assistant integration that exposes matrix zones as `media_player` entities:
- **Universal `select_source` mode (default):** Triad AMS, Control4, Monoprice 6-Zone / 110761, Russound RIO, Juke Audio, HTD Lync / MCA, Dayton Audio DAX88 / Matrio, Anthem, SnapAV, Savant, and custom MQTT/serial matrix integrations.
- **Native `triad_ams` mode:** Calls `triad_ams.turn_on_with_source(input_entity_id=...)` directly for atomic power-on + input routing on Triad AMS matrices.

### Stream Decoders (Pool Slots)
Any Home Assistant `media_player` capable of receiving `play_media` streams and feeding a matrix input:
- Dedicated multi-output streamers (e.g., openHC / Control4 EA-5 multi-out, Raspberry Pi / Snapcast / Squeezelite / MPD boxes)
- WiiM Pro / Mini / Ultra, Sonos Port, Bluesound Node, LinkPlay, Chromecast Audio, or AirPlay receivers

---

## Installation (HACS)

1. Open **HACS** in Home Assistant.
2. Click the three-dot menu (**⋮**) → **Custom repositories**.
3. Add repository URL: `https://github.com/agrafi/ha-matrix-audio-pool` with category **Integration**.
4. Search for **Matrix Audio Pool**, install it, and restart Home Assistant.
5. Go to **Settings → Devices & Services → Add Integration → Matrix Audio Pool**.

---

## Configuration

1. **Create a Pool Hub:** Choose a hub name (multiple hubs are supported), idle auto-off timeout (minutes), quiet-hours schedule, and single-slot handover behavior.
2. **Open Configure** on the hub to manage:
   - **Add stream slot:** Map each physical decoder (`media_player.streamer_1`, etc.) to its matrix routing mode (`select_source` with exact matrix source name, or `triad_ams`), optional `input_channel`, and enabled state.
   - **Enable or disable stream slots:** Quickly toggle slots as you patch or service cables in the rack.
   - **Add / Edit / Remove room:** Define logical rooms backed by 1..N `matrix_zones`, day/night wake volumes, maximum allowed volume, icon, and optional external AVR settings.

### Twin & Multi-Output Rooms
Assign **multiple** `matrix_zones` (for example `media_player.matrix_patio_left` and `media_player.matrix_patio_right`) to a single room:
- Power, routing, volume, and mute stay synchronized across all zones.
- If one zone is off while its partner is already playing (a half-off twin room), only the off zone goes through the zero-burst wake sequence (`mute → stage volume → route → settle → unmute`) matching the partner's clamped volume.
- A 2.5-second optimistic volume/mute hold prevents stale hardware poll frames from clobbering slider moves.

### External AVR Coexistence & Fail-Closed Safety
For a room where a matrix line-out feeds an AV Receiver (Denon, Marantz, Yamaha, Onkyo, Anthem, etc.):
- **TV / Console Coexistence:** Set `avr_entity` (e.g., `media_player.living_room_avr`) and `avr_source` (e.g., `CD` or `CBL/SAT`). If the AVR is currently powered on and tuned to any other source (such as a TV or game console), Matrix Audio Pool refuses to hijack playback, skips the room during multi-room joins, ignores stray volume/mute commands, and **never** powers off the AVR.
- **Fail-Closed Wake Sequence:** Mutes the matrix line-out → wakes the AVR → caps AVR volume (forcing the safe wake target if volume is `None`/unknown) → selects `avr_source` with a 2-second HDMI-CEC retry → re-caps volume in case the AVR restored per-input memory → sets matrix line-out to 100% unity (if enabled) and unmutes → unmutes the AVR last.
- **Debounced External Leave:** If someone switches the AVR remote to a TV/console or turns the AVR off manually, the room cleanly detaches from its matrix slot after a 4-second debounce (ignoring transient `unavailable`/`unknown` network blips).

---

## Music Assistant Setup Guide

Matrix Audio Pool is engineered specifically for seamless operation with **Music Assistant**:

1. **Add Player Provider:** In Music Assistant → **Settings → Players → Add Player Provider → Home Assistant MediaPlayers**.
2. **Select Only Matrix Audio Pool Rooms:** Add your Matrix Audio Pool room entities (`media_player.kitchen`, `media_player.patio`, `media_player.living_room`, etc.). Do **not** add raw matrix zone entities or physical decoder entities to Music Assistant.
3. **Avoid Duplicate Entities in Home Assistant:** For each Music Assistant player backed by Matrix Audio Pool, set **`expose_player_to_ha: false`** (or disable exposing the duplicate MA entity back to HA) so you have a single clean `media_player` per room in Home Assistant.
4. **Audio Quality:** Set the player output format to **Lossless (FLAC / PCM)** when your decoders support it (such as Squeezelite, MPD, WiiM, or openHC decoders) for bit-perfect playback through your matrix.
5. **Grouping:** Music Assistant automatically detects Home Assistant native `GROUPING` support (`join_players` / `unjoin_player`) on every Matrix Audio Pool room. Grouping rooms in Music Assistant routes them onto the leader's matrix input with 0 ms stream interruption — even when all physical decoders are currently in use.
6. **Spotify Connect:** Enable the **Spotify Connect** plugin in Music Assistant and bind it to your Matrix Audio Pool room players (or room groups) so any Spotify app on the LAN can start playback directly in any room, dynamically leasing a free pool slot on demand.

### Tip: Effortless Multi-Room Switching with a Dynamic Sync Group

When grouping individual players ad-hoc in Music Assistant, removing the original leader room can trigger MA's *"Dissolving sync group / Ungroup"* prompt. To tick and untick **any** room freely — including the first room — without dissolving the session:

1. In Music Assistant, go to **Settings → Players → Add Group Player → Sync Group**.
2. Choose a friendly name (for example, **Whole Home Audio** or **Downstairs**) and select **1 default room** (for example, **Living Room**).
3. Enable **Dynamic members: ON** in the Sync Group settings.
4. Start playback on the Sync Group, then check or uncheck any combination of rooms at any time — Matrix Audio Pool seamlessly routes rooms onto the active matrix input and promotes the next leader whenever the first room is unticked, with zero interruption and no ungroup prompt.

---

## Reliability & Concurrency Guarantees

- **Two-Level Deadlock-Free Locking:** A fast global lock protects in-memory slot/membership state only; per-room locks serialize slow matrix/AVR hardware I/O so waking a 12-second AVR never blocks other rooms.
- **Session-Sequence Guards:** Every lease and teardown increments `session_seq`; stale background stops, routes, or disconnects are silently dropped and can never stomp a freshly leased room.
- **Atomic Pool Exhaustion Handling:** Target slot selection runs *before* detaching a follower from its current group — if all slots are busy playing, the follower stays cleanly attached with zero zombie hardware state.
- **Decoder Startup Grace & Reconciliation:** Absorbs brief decoder `IDLE`/`PAUSED` transitions during track startup and reconciles automatically if the decoder fails to enter `PLAYING`.

---

## Development & Testing

```bash
# Run unit tests (Python 3.13+)
uv run --python 3.13 --with pytest --with pytest-asyncio --with voluptuous pytest -q

# Lint with ruff
uvx ruff check .
```

---

## License

MIT License — see [LICENSE](LICENSE).
