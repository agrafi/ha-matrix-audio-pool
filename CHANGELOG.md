# Changelog

All notable changes to this project will be documented in this file.

## [1.0.0] - 2026-12-22

### Added
- Initial public release of **Matrix Audio Pool** (`matrix_audio_pool`).
- Dynamic stream pool allocation across any N physical decoders/streamers and M audio matrix rooms.
- Universal `select_source` matrix routing mode (works with Control4, Monoprice, Russound, Juke, HTD, Dayton, Triad, and any standard Home Assistant `media_player` matrix zone) plus native `triad_ams` routing (`triad_ams.turn_on_with_source`).
- Native Home Assistant `media_player` grouping (`join_players` / `unjoin_player`) with zero-interruption stream reuse for Music Assistant.
- Lightweight standby `turn_on` support (`IDLE` without leasing a stream slot) so Music Assistant can pre-turn-on rooms before joining an active group even when all pool slots are busy.
- Two-level deadlock-free locking (fast global pool lock + per-room hardware I/O locks) with session-sequence guards against stale async operations.
- Multi-output / twin-zone room support (1..N synchronized matrix zones per logical room) with per-zone zero-burst wake and 2.5s optimistic volume/mute hold.
- External AVR room coexistence: TV/console busy guard, fail-closed volume capping, HDMI-CEC source retry, matrix line-out unity lock, and debounced external-leave detachment.
- Configurable quiet hours (wrap-around and same-day windows), per-room day/night wake volumes, and maximum volume clamping.
- Full UI Config Flow and Menu-Driven Options Flow for managing slots, rooms, and pool settings, plus Diagnostics support and automatic stale entity/device cleanup.
