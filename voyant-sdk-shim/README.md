# voyant-sdk-shim: Metrolla's voyant-api C++ wrapper libraries (arm64)

## Why
Voyant SDK 1.0.1's arm64 development package (`voyant-api-dev_1.0.1-1_arm64.deb`, and the same in 1.0.0 and 0.17.1) ships four of its eight static libraries built for **x86-64**:
- `libcarbon_client_cpp.a`
- `libcarbon_config.a`
- `libvoyant_playback.a`
- `libvoyant_data_recorder.a`

So nothing that uses them links on arm64, the driver included (`file in wrong format`).

They're the thin C++ wrappers declared by the package's own headers: `carbon_client.hpp`, `carbon_config.hpp`, `voyant_playback.hpp` and `voyant_data_recorder.hpp`. They sit over the large Rust FFI libraries (`libcarbon_client.a`, `libvoyant_playback_base.a`, `libvoyant_recorder.a`, `liblogging_utils.a`), which the arm64 package does ship for aarch64.

This directory implements those four wrappers. The Dockerfile builds and installs them **on arm64 only**, in place of the package's x86-64 copies. amd64 keeps Voyant's libraries untouched.

## How it was written (clean room)
- From the shipped headers' declarations and documentation only: `voyant_api/*.hpp` and `voyant_api/cbindings/*_ffi.hpp`. Each member forwards to the FFI entry point its documentation names.
- No disassembly or decompilation of Voyant's libraries.
- Where the documentation leaves behaviour open, Voyant's x86-64 libraries were run as a black box and their observable output matched (`test/probe.cpp`):
  - the start message `openFile` prints;
  - the summary `finalize()` prints;
  - a repeated `finalize()` returning true;
  - the `ramp_length` that `makeLinescanCommand` fills.

## Build
```
sh voyant-sdk-shim/build.sh /usr/include /usr/lib    # INCLUDE_ROOT holding voyant_api/, OUT_DIR
```
g++ with C++17 and `ar`. It writes the four archives under the names the package's `voyant-api-config.cmake` links.

## Proof (28-29 Nov 2026)
- **Symbols:** for each archive, the set of defined C++ symbols equals Voyant's (50, 23, 14 and 6 symbols).
- **amd64:** `test/golden.cpp` linked once against Voyant's four libraries and once against these. On both recordings of SDK v1.0.0 (`car_parking-v1_0_0.vynt`, sha256 6a1124a6…, 1,270 frames; `people_walking-v1_0_0.vynt`, sha256 f2bedd85…, 675 frames) the output is byte-identical. That covers:
  - every frame's counters, timestamps, device id, state, sensor and host state;
  - FNV-1a hashes of the points and of `xyz()`;
  - with and without invalid points;
  - the frames recorded again with `VoyantRecorder` and read back;
  - the error paths and the pure functions.
  `test/probe.cpp` output is identical too. The re-recorded `.vynt` files differ only in a 5-byte header field that also differs between two runs of Voyant's own library (a creation time).
- **arm64 (Jetson Orin Nano, native build of this repository's image):** the same golden, built in the image against these libraries, prints output byte-identical to the amd64 run against Voyant's libraries, on both recordings.
