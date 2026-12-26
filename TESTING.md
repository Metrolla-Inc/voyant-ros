# Tests (Metrolla)

Three tiers, separately named jobs in `.github/workflows/ci.yml`. `.github/workflows/docker-image.yml`
builds the image for amd64 on pull requests (not pushed; arm64 cannot link, docs/VENDOR_DIFF.md); `vendor-watch-tests.yml` tests
the weekly vendor comparison separately. The vendor's pre-commit hooks (`.pre-commit-config.yaml`)
are not run in CI.

| Tier | Command | What it proves |
|---|---|---|
| unit | `python -m pytest tests/unit tests/legacy` (+ shellcheck, hadolint in CI) | the contract (docker/voyant_env.py): every variable, default and refusal, model names (`carbon`; the Carbon Dev Kit's names refused), the HOST_IP route lookup, `SENSOR_IP` reaching the client (`fpga_target_address`), `TIME_MODE` sensor/host, the rendered parameters file, the exec line, the run/check/selfcheck commands, and that the parameters it sets are exactly the ones `src/sensor_driver.cpp` declares; the image workflow's tag step run with bash (only `v<vendor version>-metrolla.<n>` tags, from the tagged commit); the legacy entrypoint is the released command behind the opt-in block; **recording playback** (`tests/unit/test_recording.py`, `test_recording_state.py`): every `RECORDING_*` variable and combination, each refusal (paths, formats with `pcap`/`pcapng` by name, loop, stamps, metadata, state file, companions without a file, typos), the start-up check on tiny files built in the test (missing, directory, link out of the directory, unreadable, short, pcap/pcapng/MCAP magics, other bytes) and through a stand-in for `voyant_recording_probe` (the library's refusal passed on; a tool that hangs, crashes or prints something else), the recording render, the live/recording parity (every live setting equal for the same sensor; the explicit recording-only list), the state file and the run command (the node never exec'd on a refused file); the pacer and the state-file writer of the node (`include/voyant_ros/recording_playback.hpp`, compiled with the runner's g++ and driven by `tests/unit/cpp/recording_playback_test.cpp`: recorded spacing, loop seam, gap, lag, host stamps never backwards, atomic writes at most once a second) |
| regression | `python -m pytest tests/regression tests/legacy` (needs the git history: the past-bug tests read main 7e6f9aa, the vendor's v1.0.1 ef121af and main 1061d30) | goldens: the released command's record (what it prints, sources and starts, with which environment) for 8 environments (image default, repo and datablade compose, switch 0/empty, contract names without the switch, operator command, VIZ_BRIDGE_ARG=true), from the released Dockerfile (`tests/legacy/Dockerfile-released`, git blob pinned), which `docker/voyant_entrypoint.sh` must reproduce; the launch file is the released one and `config/sensor_params.yaml` the vendor's v1.0.1 one (blobs pinned); contract `check` and `check --json` output for 18 environments (accepted and refused, including the Carbon Dev Kit); past bugs, each failing on the files that had it: SIGTERM not bound, first-frame wait deaf to shutdown, errors exiting 0, spin after SIGINT (released files and the vendor's v1.0.1), voyant-api taken unpinned from "latest", Cap'n Proto unchecked, images for branches / mutable cache tags / overwritable tags / no digest, unpinned actions, an arm64 image that cannot link, the Carbon refused with the Dev Kit named instead (main 1061d30), `SENSOR_IP` never reaching the client (the vendor's v1.0.1 node); **recording playback**: `check` goldens for 3 accepted and 9 refused recording environments (the recordings directory made as the smoke test makes it, the library's answers the recorded ones of `tests/regression/recording_probe.json`); the live renders byte-identical to main before recording playback (`check --json` only gained `recording: null` and the `RECORDING_*` sources); every live parameter line of `every-variable` unchanged in `recording-every-variable`; legacy mode passing `RECORDING_*` on untouched (golden from the released command); the node never started on any refused recording; a single play never exits |
| smoke | `docker/smoke/smoke.sh IMAGE` (needs Docker and python3) | the real image: entrypoint, no command, root, voyant-api 1.0.1 with Voyant's notices, the Carbon simulator present; the released shell-form ENTRYPOINT, built by Docker from the released lines, is exactly the command the new entrypoint runs; against voyant-api 1.0.1's own Carbon simulator (`voyant_simulator`: 23,168 points, 10 Hz, multicast, answering on its FPGA register port) and a reference receiver built in the image from the same SDK (`docker/smoke/frame_dump.cpp`, CarbonClient as an observer): legacy mode (vendor parameters, on a Docker network with the simulator at 192.168.1.128) publishes `/point_cloud` frame `voyant_sensor`, every cloud one reference frame point for point, frame-time stamps, metadata; contract `check` and refusals byte-identical to the goldens; contract as uid 97000, read-only root, tmpfs /tmp, cap-drop ALL, no-new-privileges, host network and IPC, the simulated sensor at 127.0.0.2: PID 1 is the node with the rendered parameters, clouds on the contract's topic and frame matching the reference, `TIME_MODE` sensor stamps equal to the frames' own times and `host` stamps the host's clock, device metadata (voyant-api 1.0.1), the client reaching the sensor at `SENSOR_IP`, invalid points dropped, four `docker stop` and one SIGINT under load with exit 0 in under 5 s, `docker stop` with no sensor exit 0 at once and idle CPU while waiting, a port held by another process exit 1; **recording playback**: `.vynt` recordings written in the image by voyant-api's own recorder (`docker/smoke/vynt_writer.cpp`: synthetic frames, 2,048 points of which 293 dropped returns, 10 Hz), played through the contract with `--network none`, uid 97000, read-only root, cap-drop ALL: PID 1 the node with the live command line, the parameters file equal to `check`'s (voyant-api's findings included), no socket on UDP 5678/1234 and no TCP socket; 70 clouds from a 3 s file each one frame of the file point for point (valid points only) in the live layout, in frame order, wrapping to the first frame (loop), at 10 Hz within 20 %; `RECORDING_STAMPS` `now` host-clock stamps the recorded spacing apart and never backwards across the seam, `recorded` exactly the frames' times; device metadata with the writing API version; the state file counting loops, atomically; `docker stop` exit 0 in under 5 s; `RECORDING_LOOP=0`: `ended` state, the log line exactly once, 5 s of silence afterwards with the publisher still there, the container running and idle, `docker stop` exit 0; refused before the node starts: a pcap file as `vynt`, `RECORDING_FORMAT=pcap`, a missing file, an unwritable state directory; recordings cut short play their whole frames only, with voyant-api's "ends mid-entry" warning (cut inside the second frame: 1 frame; inside the last: 29 of 30; played once, the node up and idle); the goldens' recordings directory written here and voyant-api's answers compared with the recorded ones |

Run the Python tiers locally: `python -m venv .venv && .venv/bin/pip install pytest==9.0.1
pyyaml==6.0.3`, then the commands above. `REGEN=1` rewrites goldens (legacy ones only from the
released command, never from the current script).

Not covered here (needs hardware): see docs/METROLLA_DRIVER_CONTRACT.md, "Not proven".

`SMOKE_RECORDING_ONLY=1 docker/smoke/smoke.sh IMAGE` runs only the parts that need no simulated
sensor (image facts, the contract goldens, recording playback).

## Recording playback with a real recording (bench, manual)

Real recordings never go into the repository or an image, and no test downloads one. Voyant
publishes two recordings of a Carbon with voyant-sdk v1.0.0
(https://github.com/Voyant-Photonics/voyant-sdk/releases/tag/v1.0.0): `people_walking-v1_0_0.vynt`
(507,007,624 bytes, sha256 `f2bedd85c2a80a454bf245fa463698a6c17637fe52d7bc3d9bc041f80012a416`,
675 frames) and `car_parking-v1_0_0.vynt`. To play one through the contract:

```sh
mkdir -p rec state && chmod 0777 state     # rec/ holds the downloaded .vynt, mode 0644
docker run -d --name voyant-rec --network none --ipc host --user 97000:97000 --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true -e ROS_LOCALHOST_ONLY=1 \
  -v "$PWD/rec:/var/lib/metrolla/recordings:ro" -v "$PWD/state:/run/metrolla/recording-state" \
  -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=carbon -e SENSOR_ID=east \
  -e RECORDING_FILE=/var/lib/metrolla/recordings/people_walking-v1_0_0.vynt -e RECORDING_FORMAT=vynt \
  -e RECORDING_STATE_FILE=/run/metrolla/recording-state/east.json IMAGE
docker run --rm --network container:voyant-rec --ipc host --user 97000:97000 --read-only --tmpfs /tmp \
  -e ROS_LOCALHOST_ONLY=1 -e ROS_HOME=/tmp/ros --entrypoint bash IMAGE -c \
  'source /ros2_ws/install/setup.bash && ros2 topic hz /east/point_cloud'
```

`docker/smoke/vynt_dump.cpp` (built like `vynt_writer.cpp`) lists a recording's frames as
voyant-api reads them, in the reference format of `check_recording.py`, so the clouds can be
matched with the file's frames point for point (`--reference`).
