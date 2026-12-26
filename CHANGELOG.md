# Changelog (Metrolla)

Changes of the Metrolla fork on top of Voyant's voyant-ros. Tags are
`v<vendor version>-metrolla.<n>`; docs/VENDOR_DIFF.md has the vendor base and what was changed
in the vendor's files.

## [Unreleased] (next tag: v1.0.1-metrolla.3)

### Added
- **Recording playback** in contract mode (`RECORDING_FILE`; docs/METROLLA_DRIVER_CONTRACT.md,
  "Recording playback"): the node plays a `.vynt` recording (Voyant's own format) instead of a
  sensor, on the same topic, frame, namespace and QoS and with the same point fields as live,
  through the same frame-to-cloud code. No client is made and no sensor is contacted; it runs with
  `--network none`.
  - `RECORDING_FORMAT` `vynt` (required with `RECORDING_FILE`); `pcap` and `pcapng` are refused
    by name: the driver has no reader for a capture of the Carbon's UDP stream.
  - `RECORDING_LOOP` `1` (default) / `0`: after a single play the node stays up, healthy and
    silent, and logs once `recording ended (played once)`.
  - `RECORDING_STAMPS` `now` (default: host clock, recorded spacing, never backwards, also across
    the loop seam) / `recorded` (the frames' own time).
  - `RECORDING_STATE_FILE`: `{"state", "loops_done", "started_at", "ended_at"}`, written
    atomically by the contract at start and by the node after each loop and at the end.
  - `RECORDING_METADATA` is refused: a `.vynt` recording needs no side file.
  - `SENSOR_IP` is optional with a recording; every sensor setting renders as for live.
  - Start-up check, also in `check` / `check --json` (new `recording` object): path rules, the
    `.vynt` magic (`56 59 4E 54`), and voyant-api reading the first frames
    (`voyant_recording_probe`, new in the image); a recording made before voyant-api 1.0 is
    refused with Voyant's conversion command. The library's refusal is passed on in its own
    words, UTF-8 intact.
  - A recording cut short plays its whole frames only, as voyant-api 1.0.1 reads it (its
    "ends mid-entry" warning in the log); it is not refused.
  - Real-time pacing by the frames' own start times.
- Image label `com.metrolla.driver.recording="vynt"`.

### Changed
- `check --json` has a `recording` key (`null` for a live sensor) and the `RECORDING_*` entries
  in `sources`. Refusals of unknown variables list the `RECORDING_*` names among the accepted
  ones, and any other variable starting `RECORDING_` is refused in contract mode. The parameters
  file and exec line of a live sensor are unchanged, byte for byte.

## v1.0.1-metrolla.2
linux/amd64 and linux/arm64 in one image index (arm64 with `voyant-sdk-shim/`); the base image
pinned by digest; the image label `com.metrolla.driver.models`.

## v1.0.1-metrolla.1
The first image: Voyant's voyant-ros v1.0.1 with voyant-api 1.0.1 for the Voyant Carbon, the
Metrolla driver contract (opt-in), the stop and failure fixes (docs/VENDOR_DIFF.md).
