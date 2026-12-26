#!/usr/bin/env bash
# Smoke tier of the Voyant driver image (TESTING.md). Needs Docker and python3; no sudo.
# Usage: docker/smoke/smoke.sh IMAGE
#
#   1. Image facts: entrypoint, no command, root user, voyant-api 1.0.1 (and its notices); the
#      released shell-form ENTRYPOINT, built by Docker from the released Dockerfile's lines, is the
#      command docker/voyant_entrypoint.sh runs, byte for byte.
#   2. Fake sensor: voyant-api 1.0.1's own Carbon simulator (voyant_simulator, shipped in the
#      image: 23,168 points per frame at 10 Hz, multicast, with its FPGA register port so the
#      driver's clock discipline and register writes are answered); a reference receiver
#      (frame_dump.cpp, CarbonClient without ROS, an observer) receives the same stream, and every
#      cloud the driver publishes must be one of its frames, point for point.
#   3. Legacy mode (no contract, root, the image's own entrypoint and the vendor's parameters, i.e.
#      the Carbon defaults: host 192.168.1.100, sensor 192.168.1.128): on a Docker network
#      192.168.1.0/24 with the simulator at 192.168.1.128; /point_cloud, frame voyant_sensor,
#      sensor stamps, metadata.
#   4. Contract checks and refusals in the image: byte-identical to tests/regression/golden.
#   5. Contract runs as the product runs it (uid 97000, read-only root, tmpfs /tmp, cap-drop ALL,
#      no-new-privileges, host network and IPC, no command), the simulator on loopback at
#      127.0.0.2, not voyant-api's default sensor address: the node is PID 1 with the rendered
#      parameters; clouds on the contract's topic and frame; TIME_MODE sensor stamps are the
#      frames' own times, TIME_MODE host stamps the host's clock; invalid points dropped; device
#      metadata; the client reached the sensor at SENSOR_IP; docker stop under load (four times)
#      and SIGINT end it with exit 0; docker stop with no sensor ends it at once (exit 0) and it
#      idles while waiting; a port it cannot bind ends it with exit 1.
#   6. Recording playback (RECORDING_FILE): .vynt recordings written here by voyant-api's own
#      recorder (vynt_writer.cpp, built in the image like frame_dump), played through the contract
#      with no network at all (--network none, uid 97000, read-only root): the node is PID 1 with
#      the rendered parameters and no socket on the sensor's ports; every cloud on the live topic
#      is one frame of the file, point for point, in the live layout, the frames in order and
#      again from the first after the last (loop), at the recording's own rate; RECORDING_STAMPS
#      now: host-clock stamps that never go backwards across the loop seam, recorded: the frames'
#      own times; the state file counts the loops; RECORDING_LOOP=0 ends with state "ended", one
#      log line, no more clouds and the container still running; docker stop exits 0; a file the
#      library cannot read is refused (exit 1) before the node starts; a recording cut short (a
#      writer that crashed, a full disk) plays its whole frames only, as voyant-api reads it.
#
# SMOKE_RECORDING_ONLY=1 runs only the parts that need no simulated sensor (1, 4 and 6).
set -euo pipefail

IMAGE=${1:?usage: smoke.sh IMAGE}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
WORK=$(mktemp -d)
chmod 0777 "$WORK"
PREFIX=${SMOKE_PREFIX:-voyant-smoke}  # container, network and temporary image names
NAME=$PREFIX-$$
FAKE=$PREFIX-fake-$$
REF=$PREFIX-ref-$$
NET=$PREFIX-net-$$
FAILED=0
HARDENED=(--user 97000:97000 --read-only --tmpfs /tmp --cap-drop ALL
          --security-opt no-new-privileges:true --network host --ipc host)
GROUP=239.255.48.84  # the Carbon client's multicast group (vendor default)
SENSOR=127.0.0.2     # the simulated sensor in the contract runs (loopback, host network)
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
BLOCKER_PID=

fail() { echo "SMOKE FAIL: $*" >&2; FAILED=1; }
ok() { echo "ok: $*"; }
expect() { local msg=$1; shift; if "$@"; then ok "$msg"; else fail "$msg"; fi; }
cleanup() {
    docker rm -f "$NAME" "$FAKE" "$REF" "$NAME-rec" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    if [[ -n "$BLOCKER_PID" ]]; then kill "$BLOCKER_PID" 2>/dev/null || true; fi
    rm -rf "$WORK"
}
trap cleanup EXIT

# start_fake ADDR PORT [NETWORK-ARGS...] -- [SIMULATOR-ARGS...]: voyant-api's Carbon simulator,
# streaming to GROUP:PORT from ADDR, its FPGA register port on ADDR:1234.
start_fake() {
    local addr=$1 port=$2; shift 2
    local net=()
    while [[ $# -gt 0 && "$1" != -- ]]; do net+=("$1"); shift; done
    [[ $# -gt 0 ]] && shift
    docker rm -f "$FAKE" >/dev/null 2>&1 || true
    docker run -d --name "$FAKE" "${net[@]}" --user 97000:97000 --read-only \
        --entrypoint voyant_simulator "$IMAGE" --bind-addr "$addr:0" --group-addr "$GROUP:$port" \
        --fpga-listen-addr "$addr:1234" "$@" >/dev/null
}
stop_fake() { docker rm -f "$FAKE" >/dev/null 2>&1 || true; }

# start_ref LABEL PORT IFACE SENSOR [NETWORK-ARGS...] [-- diagnostic]: the reference receiver
# (an observer: it sends nothing to the sensor), 600 frames (60 s) at most.
start_ref() {
    local label=$1 port=$2 iface=$3 sensor=$4; shift 4
    local net=() extra=()
    while [[ $# -gt 0 && "$1" != -- ]]; do net+=("$1"); shift; done
    [[ $# -gt 0 ]] && { shift; extra=("$@"); }
    docker rm -f "$REF" >/dev/null 2>&1 || true
    docker run -d --name "$REF" "${net[@]}" --user 97000:97000 --read-only -v "$WORK:/work" \
        --entrypoint /work/frame_dump "$IMAGE" "0.0.0.0:$port" "$GROUP" "$iface" "$sensor:1234" 600 \
        "/work/$label.ref" "${extra[@]}" >/dev/null
}
stop_ref() { docker rm -f "$REF" >/dev/null 2>&1 || true; }

# check_cloud LABEL TIME_MODE USER TOPIC FRAME [METADATA_TOPIC]: the cloud check, in the image, as
# USER, on the host network and IPC. The checker runs as the driver's uid: with host IPC, Fast DDS
# delivers through shared memory, and a subscriber of another uid gets discovery but no data.
check_cloud() {
    local label=$1 mode=$2 user=$3 topic=$4 frame=$5 meta=${6:-}
    set +e
    docker run --rm --network host --ipc host --user "$user" --read-only --tmpfs /tmp \
        -e ROS_HOME=/tmp/ros -e ROS_LOG_DIR=/tmp/ros/log -v "$HERE:/smoke:ro" -v "$WORK:/work:ro" \
        --entrypoint bash "$IMAGE" -c \
        "source /ros2_ws/install/setup.bash && exec python3 /smoke/check_cloud.py --topic '$topic' \
         --frame '$frame' --reference '/work/$label.ref' --time-mode '$mode' \
         ${meta:+--metadata-topic '$meta'} --clouds 5 --timeout 90" \
        > "$WORK/$label.check.json" 2> "$WORK/$label.check.err"
    local code=$?
    set -e
    report_check "$label" "$code"
}

# check_cloud_in LABEL TIME_MODE TOPIC FRAME [METADATA_TOPIC]: the same check run inside the
# driver's own container (legacy mode, on its own Docker network).
check_cloud_in() {
    local label=$1 mode=$2 topic=$3 frame=$4 meta=${5:-}
    set +e
    docker exec -e ROS_HOME=/tmp/ros-check -e ROS_LOG_DIR=/tmp/ros-check/log "$NAME" bash -c \
        "source /ros2_ws/install/setup.bash && exec python3 /smoke/check_cloud.py --topic '$topic' \
         --frame '$frame' --reference '/work/$label.ref' --time-mode '$mode' \
         ${meta:+--metadata-topic '$meta'} --clouds 5 --timeout 90" \
        > "$WORK/$label.check.json" 2> "$WORK/$label.check.err"
    local code=$?
    set -e
    report_check "$label" "$code"
}

report_check() {
    local label=$1 code=$2
    cat "$WORK/$label.check.json"
    if [[ $code -ne 0 ]]; then
        tail -20 "$WORK/$label.check.err" >&2
        echo "--- $label driver log (tail)"; docker logs --tail 30 "$NAME" 2>&1 || true
        echo "--- reference receiver log (tail)"; docker logs --tail 5 "$REF" 2>&1 || true
        echo "--- simulator log (tail)"; docker logs --tail 5 "$FAKE" 2>&1 || true
        return 1
    fi
}

# stop_exit [SIGNAL]: docker stop (SIGTERM, 10 s grace) or docker kill -s SIGNAL, then wait;
# prints "exit-code seconds".
stop_exit() {
    local code start end
    start=$(date +%s.%N)
    if [[ -n "${1:-}" ]]; then
        docker kill -s "$1" "$NAME" >/dev/null
        timeout 15 docker wait "$NAME" >/dev/null || docker stop -t 1 "$NAME" >/dev/null
    else
        docker stop -t 10 "$NAME" >/dev/null
    fi
    end=$(date +%s.%N)
    code=$(docker inspect -f '{{.State.ExitCode}}' "$NAME")
    if [[ "$code" != 0 ]]; then
        echo "--- exit $code; log (tail)" >&2
        docker logs --tail 30 "$NAME" >&2 2>&1 || true
    fi
    echo "$code $(python3 -c "print(round($end - $start, 1))")"
}

# ---------------------------------------------------------------------------------------------
echo "== 1. image facts"
facts=$(docker image inspect -f '{{json .Config.Entrypoint}} {{json .Config.Cmd}} user={{.Config.User}} workdir={{.Config.WorkingDir}}' "$IMAGE")
echo "$facts"
expect "entrypoint /voyant_entrypoint.sh, no command, root, workdir /ros2_ws" \
    test "$facts" = '["/voyant_entrypoint.sh"] null user= workdir=/ros2_ws'
expect "the image's /voyant_entrypoint.sh is this checkout's" \
    cmp -s <(docker run --rm --entrypoint cat "$IMAGE" /voyant_entrypoint.sh) "$REPO/docker/voyant_entrypoint.sh"
expect "voyant-api 1.0.1 installed" test \
    "$(docker run --rm --entrypoint dpkg-query "$IMAGE" -W -f '${Package}=${Version} ' voyant-api voyant-api-dev)" \
    = "voyant-api=1.0.1-1 voyant-api-dev=1.0.1-1 "
expect "Voyant's notices are in the image (/usr/share/doc/voyant-api)" \
    docker run --rm --entrypoint grep "$IMAGE" -q "Voyant Photonics" /usr/share/doc/voyant-api/copyright
expect "the Carbon simulator is in the image" \
    docker run --rm --entrypoint test "$IMAGE" -x /usr/bin/voyant_simulator

# The released ENTRYPOINT as Docker built it: the released Dockerfile's SHELL and ENTRYPOINT lines
# on top of this image (no network, a second), then its Config.Entrypoint.
mkdir -p "$WORK/released"
{
    echo "FROM $IMAGE"
    grep '^SHELL ' "$REPO/tests/legacy/Dockerfile-released"
    sed -n '/^ENTRYPOINT /,/^    fi$/p' "$REPO/tests/legacy/Dockerfile-released"
} > "$WORK/released/Dockerfile"
docker build -q -t "$PREFIX-released:$$" "$WORK/released" >/dev/null
released=$(docker image inspect -f '{{json .Config.Entrypoint}}' "$PREFIX-released:$$")
docker rmi "$PREFIX-released:$$" >/dev/null
python3 - "$released" "$REPO/docker/voyant_entrypoint.sh" > "$WORK/released.cmp" <<'EOF'
import json, sys
entry = json.loads(sys.argv[1])
line = [l for l in open(sys.argv[2]).read().splitlines() if l.startswith("exec /bin/bash -c '")][0]
print("same" if entry[:2] == ["/bin/bash", "-c"] and len(entry) == 3
      and line == "exec /bin/bash -c '" + entry[2] + "'" else "differs: %r" % entry)
EOF
cat "$WORK/released.cmp"
expect "the released shell-form ENTRYPOINT is /bin/bash -c with exactly the command voyant_entrypoint.sh runs" \
    grep -qx same "$WORK/released.cmp"

echo "== 2. reference receiver and recording writer: built against the image's voyant-api"
docker run --rm -v "$HERE:/smoke:ro" -v "$WORK:/work" --entrypoint bash "$IMAGE" -c \
    "g++ -std=c++17 -O2 -Wall -Wextra /smoke/frame_dump.cpp -I/usr/include/voyant_api \
     -I/usr/include/voyant_api/cbindings -lcarbon_client_cpp -lcarbon_config -lcarbon_client \
     -llogging_utils -lpthread -ldl -lm -o /work/frame_dump && chmod 0755 /work/frame_dump"
expect "frame_dump built" test -x "$WORK/frame_dump"
# vynt_writer.cpp writes .vynt recordings with voyant-api's own recorder (on amd64 Voyant's
# library, on arm64 the shim's wrapper over Voyant's aarch64 core).
docker run --rm -v "$HERE:/smoke:ro" -v "$WORK:/work" --entrypoint bash "$IMAGE" -c \
    "g++ -std=c++17 -O2 -Wall -Wextra /smoke/vynt_writer.cpp -I/usr/include/voyant_api \
     -I/usr/include/voyant_api/cbindings -Wl,--start-group -lvoyant_data_recorder \
     -lvoyant_recorder -lcarbon_client -llogging_utils -Wl,--end-group -lpthread -ldl -lm \
     -o /work/vynt_writer && chmod 0755 /work/vynt_writer"
expect "vynt_writer built" test -x "$WORK/vynt_writer"
# write_vynt DIR NAME FRAMES POINTS: a 10 Hz recording DIR/NAME.vynt and its reference NAME.ref.
write_vynt() {
    docker run --rm --user 97000:97000 --read-only -v "$WORK:/work" --entrypoint /work/vynt_writer \
        "$IMAGE" "/work/$1/$2.vynt" "/work/$2.ref" "$3" 10 "$4" 2>&1 | tail -1
}
# The recordings directory of the contract goldens (tests/regression): the files of
# tests/fixtures/recordings; synthetic.vynt, 12 frames of 128 points, written here (the
# regression tier stands a file of the same size in for it, and the recorded answers of
# voyant_recording_probe for the library: tests/regression/recording_probe.json); and
# broken.vynt, the .vynt magic followed by 60 zero bytes.
mkdir -m 0777 "$WORK/fixtures"
cp "$REPO"/tests/fixtures/recordings/* "$WORK/fixtures/"
write_vynt fixtures synthetic 12 128
{ printf 'VYNT'; head -c 60 /dev/zero; } > "$WORK/fixtures/broken.vynt"
mkdir -m 0755 "$WORK/fixtures/site"
ln -s ../synthetic.vynt "$WORK/fixtures/site/synthetic-copy.vynt"
for name in synthetic broken; do
    docker run --rm --user 97000:97000 --read-only -v "$WORK/fixtures:/var/lib/metrolla/recordings:ro" \
        --entrypoint /ros2_ws/install/voyant_ros/lib/voyant_ros/voyant_recording_probe "$IMAGE" \
        "/var/lib/metrolla/recordings/$name.vynt" 20 2>/dev/null | tail -1 > "$WORK/$name.probe" || true
    echo "$name.vynt: $(wc -c < "$WORK/fixtures/$name.vynt" | tr -d ' ') bytes, voyant_recording_probe: $(cat "$WORK/$name.probe")"
done
expect "synthetic.vynt and broken.vynt: size and voyant-api's answer are the recorded ones (tests/regression/recording_probe.json)" \
    python3 - "$REPO/tests/regression/recording_probe.json" "$WORK" <<'PY'
import json, os, sys
recorded, work = json.load(open(sys.argv[1])), sys.argv[2]
ok = True
for name, want in recorded.items():
    stem = name[:-len(".vynt")]
    size = os.path.getsize(f"{work}/fixtures/{name}")
    got = json.loads(open(f"{work}/{stem}.probe").read() or "null")
    if size != want["bytes"] or got != want["probe"]:
        print(f"{name}: {size} bytes {json.dumps(got)}; recorded {want['bytes']} bytes {json.dumps(want['probe'])}")
        ok = False
sys.exit(0 if ok else 1)
PY

live_parts() { [[ -z "${SMOKE_RECORDING_ONLY:-}" ]]; }
if live_parts; then
# ---------------------------------------------------------------------------------------------
echo "== 3. legacy mode (no contract): the image's entrypoint and the vendor's sensor_params.yaml"
# The vendor's parameters are the Carbon defaults: the host at 192.168.1.100, the sensor (the
# client's register target, voyant-api's default) at 192.168.1.128. A Docker network gives every
# container its address; the check runs inside the driver's container (same network and IPC).
docker network create --subnet 192.168.1.0/24 "$NET" >/dev/null
start_fake 192.168.1.128 5678 --network "$NET" --ip 192.168.1.128
start_ref legacy 5678 192.168.1.101 192.168.1.128 --network "$NET" --ip 192.168.1.101
docker run -d --name "$NAME" --network "$NET" --ip 192.168.1.100 \
    -v "$HERE:/smoke:ro" -v "$WORK:/work:ro" "$IMAGE" >/dev/null
expect "legacy: /point_cloud, frame voyant_sensor, sensor stamps, every cloud a reference frame, metadata" \
    check_cloud_in legacy sensor /point_cloud voyant_sensor /device_metadata
docker logs "$NAME" > "$WORK/legacy.log" 2>&1 || true
expect "legacy: the released entrypoint's output" \
    grep -q "Starting with minimal sensor driver" "$WORK/legacy.log"
expect "legacy: the client talked to the sensor at voyant-api's default 192.168.1.128:1234" \
    grep -q "Connecting to sensor: 192.168.1.128:1234" "$WORK/legacy.log"
read -r code secs < <(stop_exit)
echo "legacy: docker stop exit $code after ${secs}s (informational: the released entrypoint's bash is PID 1 and does not pass SIGTERM on)"
echo "Legacy docker stop: exit $code after ${secs} s (bash is PID 1; not changed)." >> "$SUMMARY"
docker rm -f "$NAME" >/dev/null
stop_ref
stop_fake
docker network rm "$NET" >/dev/null
fi

# ---------------------------------------------------------------------------------------------
echo "== 4. contract check and refusals in the image (goldens)"
for case in "$REPO"/tests/regression/cases/*.env; do
    stem=$(basename "$case" .env)
    switch=(-e METROLLA_DRIVER_CONTRACT=1)
    grep -q '^METROLLA_DRIVER_CONTRACT=' "$case" && switch=()
    for json in "" "--json"; do
        golden="$REPO/tests/regression/golden/contract/$stem${json:+.json}.golden"
        set +e
        # shellcheck disable=SC2086  # $json is empty or one word
        docker run --rm "${HARDENED[@]}" "${switch[@]}" --env-file "$case" \
            -v "$WORK/fixtures:/var/lib/metrolla/recordings:ro" "$IMAGE" check $json \
            > "$WORK/out" 2> "$WORK/err"
        code=$?
        set -e
        { echo "exit: $code"; echo "--- stdout"; cat "$WORK/out"; echo "--- stderr"; cat "$WORK/err"; } > "$WORK/got"
        if cmp -s "$WORK/got" "$golden"; then ok "check $stem ${json}"; else
            fail "check $stem ${json}: differs from its golden"; diff "$golden" "$WORK/got" | head -20 || true; fi
    done
done
set +e
docker run --rm "${HARDENED[@]}" -e METROLLA_DRIVER_CONTRACT=1 "$IMAGE" > "$WORK/out" 2>&1
code=$?
set -e
expect "contract with nothing set: exit 1, refusing to start" \
    bash -c "[[ $code -eq 1 ]] && grep -q 'voyant-driver: refusing to start: LIDAR_MODEL is not set' '$WORK/out'"
set +e
docker run --rm "${HARDENED[@]}" -e METROLLA_DRIVER_CONTRACT=yes "$IMAGE" > "$WORK/out" 2>&1
code=$?
set -e
expect "contract switch 'yes': exit 1, refused" \
    bash -c "[[ $code -eq 1 ]] && grep -q \"METROLLA_DRIVER_CONTRACT='yes' is not a contract version\" '$WORK/out'"
set +e
docker run --rm "${HARDENED[@]}" -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=voyant-carbon-dev-kit \
    -e SENSOR_IP=192.168.20.20 "$IMAGE" > "$WORK/out" 2>&1
code=$?
set -e
expect "contract with the Carbon Dev Kit: exit 1, refused with the reason" \
    bash -c "[[ $code -eq 1 ]] && grep -q 'the Carbon Dev Kit (Meadowlark) is not a target' '$WORK/out'"

if live_parts; then
# ---------------------------------------------------------------------------------------------
echo "== 5. contract runs (uid 97000, read-only, tmpfs /tmp, cap-drop ALL, host network and IPC)"
contract_start() {  # extra -e args...
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker run -d --name "$NAME" "${HARDENED[@]}" -e METROLLA_DRIVER_CONTRACT=1 \
        -e LIDAR_MODEL=carbon -e SENSOR_IP="$SENSOR" "$@" "$IMAGE" >/dev/null
}

start_fake "$SENSOR" 5678 --network host
start_ref east 5678 127.0.0.1 "$SENSOR" --network host
contract_start -e SENSOR_ID=east -e FRAME_ID=east_lidar
expect "contract (TIME_MODE sensor): /east/point_cloud, frame east_lidar, frame-time stamps, every cloud a reference frame, metadata" \
    check_cloud east sensor 97000:97000 /east/point_cloud east_lidar /east/device_metadata
pid1=$(docker exec "$NAME" cat /proc/1/cmdline | tr '\0' ' ')
echo "PID 1: $pid1"
expect "the node is PID 1 with the rendered parameters" \
    test "$pid1" = "/ros2_ws/install/voyant_ros/lib/voyant_ros/voyant_sensor_node --ros-args -r __ns:=/east -r point_cloud:=point_cloud --params-file /tmp/voyant/params.yaml "
docker run --rm "${HARDENED[@]}" -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=carbon \
    -e SENSOR_IP="$SENSOR" -e SENSOR_ID=east -e FRAME_ID=east_lidar "$IMAGE" check | sed '$d' > "$WORK/expected.yaml"
expect "the file the node read is what check renders" \
    cmp -s <(docker exec "$NAME" cat /tmp/voyant/params.yaml) "$WORK/expected.yaml"
expect "running as uid 97000" test "$(docker exec "$NAME" id -u)" = 97000
docker logs "$NAME" > "$WORK/east.log" 2>&1 || true
expect "the client talked to the sensor at SENSOR_IP ($SENSOR:1234), not voyant-api's default" \
    grep -q "Connecting to sensor: $SENSOR:1234" "$WORK/east.log"
expect "its register writes and clock discipline reached the sensor (no register or time-sync error)" \
    bash -c "! grep -E 'register-IO actor disabled|failed to set network.push_dest_ip|time-sync update failed' '$WORK/east.log'"
stats=$(docker stats --no-stream --format '{{.CPUPerc}} {{.MemUsage}}' "$NAME")
echo "Contract, Carbon simulator at 23,168 points x 10 Hz: CPU and memory $stats" | tee -a "$SUMMARY"
read -r code secs < <(stop_exit)
expect "docker stop under load: exit 0 (got $code after ${secs}s)" test "$code" = 0
expect "docker stop under load took under 5 s (${secs}s)" python3 -c "import sys; sys.exit(0 if $secs < 5 else 1)"
docker logs "$NAME" > "$WORK/east.log" 2>&1 || true
expect "the node logged its clean stop" grep -q "Shutting down the node" "$WORK/east.log"
stop_ref
for i in 1 2 3; do
    contract_start -e SENSOR_ID=east
    sleep $((4 + i))
    read -r code secs < <(stop_exit)
    expect "repeat docker stop $i under load: exit 0 (got $code after ${secs}s)" test "$code" = 0
done
contract_start
sleep 6
read -r code secs < <(stop_exit INT)
expect "SIGINT under load: exit 0 (got $code after ${secs}s)" test "$code" = 0
expect "SIGINT under load took under 5 s (${secs}s)" python3 -c "import sys; sys.exit(0 if $secs < 5 else 1)"
docker rm -f "$NAME" >/dev/null
stop_fake

# TIME_MODE host, invalid points dropped (the simulator perturbs 20 % of the points; the reference
# keeps them, in diagnostic mode), port 5700, absolute topic.
start_fake "$SENSOR" 5700 --network host -- --noisy-points-percent 0.2
start_ref drop 5700 127.0.0.1 "$SENSOR" --network host -- diagnostic
contract_start -e DATA_PORT=5700 -e POINTCLOUD_TOPIC=/lidar/points -e TIME_MODE=host
expect "contract (TIME_MODE host, port 5700, absolute topic): /lidar/points, host stamps, only the valid points of each frame" \
    check_cloud drop host 97000:97000 /lidar/points voyant_sensor
expect "points were dropped (published fewer than the frame had)" python3 - "$WORK/drop.check.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))["matched"]
sys.exit(0 if m and all(x["points"] < x["of"] for x in m) else 1)
PY
read -r code secs < <(stop_exit)
expect "docker stop: exit 0 (got $code)" test "$code" = 0
docker rm -f "$NAME" >/dev/null
stop_ref
stop_fake

# No sensor: waits idle, stops at once.
contract_start -e DATA_PORT=5800
sleep 6
cpu=$(docker stats --no-stream --format '{{.CPUPerc}}' "$NAME" | tr -d '%')
echo "waiting for a sensor: CPU ${cpu}%"
expect "waiting for the first frame idles (CPU ${cpu}% < 20%)" python3 -c "import sys; sys.exit(0 if float('$cpu') < 20 else 1)"
read -r code secs < <(stop_exit)
expect "docker stop with no sensor: exit 0 (got $code after ${secs}s)" test "$code" = 0
expect "docker stop with no sensor took under 5 s (${secs}s)" python3 -c "import sys; sys.exit(0 if $secs < 5 else 1)"
docker logs "$NAME" > "$WORK/nosensor.log" 2>&1 || true
expect "it said it stopped before the first frame" grep -q "Stopped before the first frame arrived" "$WORK/nosensor.log"
docker rm -f "$NAME" >/dev/null

# A port it cannot bind (held without SO_REUSEADDR): exit 1, not a silent hang.
python3 -c "import socket, time; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(('0.0.0.0', 5900)); time.sleep(120)" &
BLOCKER_PID=$!
sleep 1
contract_start -e DATA_PORT=5900
set +e
timeout 30 docker wait "$NAME" > "$WORK/wait" 2>&1
set -e
code=$(docker inspect -f '{{.State.ExitCode}}' "$NAME")
running=$(docker inspect -f '{{.State.Running}}' "$NAME")
docker logs "$NAME" > "$WORK/busy.log" 2>&1 || true
tail -5 "$WORK/busy.log"
expect "port in use: the node exits 1 (running=$running, exit $code)" test "$running/$code" = false/1
expect "port in use: logged as fatal" grep -q "Fatal" "$WORK/busy.log"
docker rm -f "$NAME" >/dev/null
kill "$BLOCKER_PID" 2>/dev/null || true
BLOCKER_PID=
fi

# ---------------------------------------------------------------------------------------------
echo "== 6. recording playback (RECORDING_FILE): .vynt recordings, no network"
mkdir -m 0777 "$WORK/rec" "$WORK/state"
# 10 Hz recordings of 2048 points a frame (1755 of them valid).
write_vynt rec loop 30 2048   # 3 s
write_vynt rec once 10 2048   # 1 s
expect "the recordings start with the .vynt magic (56 59 4e 54, 'VYNT')" \
    test "$(head -c 4 "$WORK/rec/loop.vynt")$(head -c 4 "$WORK/rec/once.vynt")" = VYNTVYNT
# Cut short inside the second frame and inside the last frame. voyant-api 1.0.1 writes 40 bytes
# before the first frame and 73,932 bytes a frame of 2048 points (loop.vynt: 30 frames, 2,218,000
# bytes), so cut-early.vynt holds 1 whole frame and cut-late.vynt 29.
head -c 100000 "$WORK/rec/loop.vynt" > "$WORK/rec/cut-early.vynt"
head -c $(($(wc -c < "$WORK/rec/loop.vynt") - 30000)) "$WORK/rec/loop.vynt" > "$WORK/rec/cut-late.vynt"
cp "$REPO/tests/fixtures/recordings/capture.pcap" "$WORK/rec/capture.pcap"
chmod 0644 "$WORK/rec/cut-early.vynt" "$WORK/rec/cut-late.vynt" "$WORK/rec/capture.pcap"

# The product's restrictions, and no network at all: the driver must not need a sensor.
# NONET_NO_STATE leaves the state directory out, for a run that mounts its own there (Docker
# refuses two mounts on one path with exit 125).
NONET_NO_STATE=(--network none --ipc host --user 97000:97000 --read-only --tmpfs /tmp --cap-drop ALL
                --security-opt no-new-privileges:true -e ROS_LOCALHOST_ONLY=1
                -v "$WORK/rec:/var/lib/metrolla/recordings:ro")
NONET=("${NONET_NO_STATE[@]}" -v "$WORK/state:/run/metrolla/recording-state")
REC=$NAME-rec
# rec_start NAME [-e ...]: play /var/lib/metrolla/recordings/NAME.vynt as sensor "east".
rec_start() {
    local file=$1; shift
    docker rm -f "$REC" >/dev/null 2>&1 || true
    docker run -d --name "$REC" "${NONET[@]}" -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=carbon \
        -e SENSOR_ID=east -e FRAME_ID=east_lidar -e RECORDING_FORMAT=vynt \
        -e "RECORDING_FILE=/var/lib/metrolla/recordings/$file.vynt" "$@" "$IMAGE" >/dev/null
}
# rec_check LABEL REFERENCE ARGS...: check_recording.py in the driver's network namespace (loopback
# only), as its uid; the report in $WORK/LABEL.check.json.
rec_check() {
    local label=$1 reference=$2; shift 2
    set +e
    docker run --rm --network "container:$REC" --ipc host --user 97000:97000 --read-only --tmpfs /tmp \
        --cap-drop ALL --security-opt no-new-privileges:true -e ROS_LOCALHOST_ONLY=1 \
        -e ROS_HOME=/tmp/ros -e ROS_LOG_DIR=/tmp/ros/log -v "$HERE:/smoke:ro" \
        -v "$reference:/reference:ro" --entrypoint bash "$IMAGE" -c \
        "source /ros2_ws/install/setup.bash && exec python3 /smoke/check_recording.py \
         --topic /east/point_cloud --frame east_lidar --reference /reference --rate 10 $*" \
        > "$WORK/$label.check.json" 2> "$WORK/$label.check.err"
    local code=$?
    set -e
    python3 - "$WORK/$label.check.json" <<'PY' || cat "$WORK/$label.check.json"
import json, sys
d = json.load(open(sys.argv[1]))
print(json.dumps({k: d[k] for k in d if k not in ("layout",)}))
PY
    if [[ $code -ne 0 ]]; then
        tail -20 "$WORK/$label.check.err" >&2
        echo "--- $label driver log (tail)"; docker logs --tail 30 "$REC" 2>&1 || true
        return 1
    fi
}
rec_stop_exit() {  # docker stop, then "exit-code seconds"
    local start end
    start=$(date +%s.%N)
    docker stop -t 10 "$REC" >/dev/null
    end=$(date +%s.%N)
    echo "$(docker inspect -f '{{.State.ExitCode}}' "$REC") $(python3 -c "print(round($end - $start, 1))")"
}

# 6a. A 3 s recording in a loop (the default), host-time stamps (the default), a state file.
rec_start loop -e RECORDING_STATE_FILE=/run/metrolla/recording-state/east.json
expect "loop: 70 clouds from a 3 s recording, each a frame of the file point for point, in order, wrapping; 10 Hz; host stamps never backwards; metadata" \
    rec_check loop "$WORK/loop.ref" --stamps now --clouds 70 --loops --metadata-topic /east/device_metadata
pid1=$(docker exec "$REC" cat /proc/1/cmdline | tr '\0' ' ')
echo "PID 1: $pid1"
expect "the node is PID 1, started exactly as for a live sensor" \
    test "$pid1" = "/ros2_ws/install/voyant_ros/lib/voyant_ros/voyant_sensor_node --ros-args -r __ns:=/east -r point_cloud:=point_cloud --params-file /tmp/voyant/params.yaml "
docker run --rm "${NONET[@]}" -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=carbon -e SENSOR_ID=east \
    -e FRAME_ID=east_lidar -e RECORDING_FORMAT=vynt -e RECORDING_FILE=/var/lib/metrolla/recordings/loop.vynt \
    -e RECORDING_STATE_FILE=/run/metrolla/recording-state/east.json "$IMAGE" check | sed '$d' > "$WORK/rec-expected.yaml"
expect "the file the node read is what check renders (the library's findings included)" \
    cmp -s <(docker exec "$REC" cat /tmp/voyant/params.yaml) "$WORK/rec-expected.yaml"
grep '^# Found' "$WORK/rec-expected.yaml" || true
expect "check found the recording through voyant-api (the first 20 frames read, 1755 valid points a frame)" \
    grep -q "^# Found: a recording written by voyant-api 1.0.1, device SIM-SW, 1755 points in the first frame, frames 0.100 s apart (the first 20 frames read)" "$WORK/rec-expected.yaml"
# No socket on the sensor's ports in the driver's network namespace: the data port (UDP 5678 =
# 0x162E) and the register port (1234 = 0x04D2); and no TCP socket at all.
docker exec "$REC" cat /proc/net/udp /proc/net/udp6 > "$WORK/rec-udp.txt" || fail "cannot read the driver's socket table"
docker exec "$REC" cat /proc/net/tcp /proc/net/tcp6 > "$WORK/rec-tcp.txt" || fail "cannot read the driver's socket table"
expect "no socket on port 5678 or 1234 in the driver's namespace (no client was made)" \
    bash -c "! awk '{print \$2}' '$WORK/rec-udp.txt' | grep -Eiq ':(162E|04D2)\$'"
expect "no TCP socket in the driver's namespace" test "$(grep -vc 'local_address' "$WORK/rec-tcp.txt")" = 0
docker logs "$REC" > "$WORK/rec-loop.log" 2>&1 || true
expect "the start line names the recording and no sensor" \
    grep -q "voyant-driver: Voyant Carbon (voyant-api 1.0.1, firmware FPGA v1.5.6 / MCU v4.1.0) recording /var/lib/metrolla/recordings/loop.vynt (vynt, loop, stamps now), no sensor contacted" "$WORK/rec-loop.log"
expect "the node says what it plays, and never connects" \
    bash -c "grep -q 'Playing recording /var/lib/metrolla/recordings/loop.vynt (written by voyant-api 1.0.1; in a loop; stamps: host time, recorded spacing); no sensor is contacted' '$WORK/rec-loop.log' && ! grep -q 'Connecting to sensor' '$WORK/rec-loop.log'"
cat "$WORK/state/east.json" || true
expect "the state file says playing, at least two loops done" python3 -c '
import json, re, sys
d = json.load(open(sys.argv[1]))
assert d["state"] == "playing" and d["loops_done"] >= 2 and "ended_at" not in d, d
assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", d["started_at"]), d
' "$WORK/state/east.json"
expect "no temporary file is left beside the state file" test "$(ls -A "$WORK/state")" = east.json
stats=$(docker stats --no-stream --format '{{.CPUPerc}} {{.MemUsage}}' "$REC")
echo "Recording playback, 1755 points x 10 Hz: CPU and memory $stats" | tee -a "$SUMMARY"
read -r code secs < <(rec_stop_exit)
expect "docker stop while playing: exit 0 (got $code after ${secs}s)" test "$code" = 0
expect "docker stop while playing took under 5 s (${secs}s)" python3 -c "import sys; sys.exit(0 if $secs < 5 else 1)"

# 6b. RECORDING_STAMPS=recorded: the frames' own times.
rec_start loop -e RECORDING_STAMPS=recorded
expect "recorded stamps: every cloud carries its frame's recorded time, exactly" \
    rec_check recorded "$WORK/loop.ref" --stamps recorded --clouds 35 --loops
docker rm -f "$REC" >/dev/null

# 6c. RECORDING_LOOP=0: the 1 s file once, then "ended", one log line, the node up and silent.
rec_start once -e RECORDING_LOOP=0 -e RECORDING_STATE_FILE=/run/metrolla/recording-state/once.json
for _ in $(seq 1 60); do
    grep -qs '"ended"' "$WORK/state/once.json" && break
    sleep 1
done
expect "single play: no cloud is published after the end (5 s of listening)" \
    rec_check silent "$WORK/once.ref" --stamps now --silence 5
docker logs "$REC" > "$WORK/rec-once.log" 2>&1 || true
cat "$WORK/state/once.json" || true
expect "single play: the log says 'recording ended (played once)' exactly once" \
    test "$(grep -cx 'recording ended (played once)' "$WORK/rec-once.log")" = 1
expect "single play: all 10 frames were published" grep -q "10 frames published; staying up and idle" "$WORK/rec-once.log"
expect "single play: the state file says ended, 1 play, with both times" python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
assert d["state"] == "ended" and d["loops_done"] == 1, d
assert d["started_at"].endswith("Z") and d["ended_at"].endswith("Z") and d["ended_at"] >= d["started_at"], d
' "$WORK/state/once.json"
expect "single play: the container is still running after the end" \
    test "$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$REC")" = "true 0"
cpu=$(docker stats --no-stream --format '{{.CPUPerc}}' "$REC" | tr -d '%')
expect "single play: idle after the end (CPU ${cpu}% < 20%)" python3 -c "import sys; sys.exit(0 if float('$cpu') < 20 else 1)"
read -r code secs < <(rec_stop_exit)
expect "single play: docker stop after the end: exit 0 (got $code after ${secs}s)" test "$code" = 0

# 6d. Files that cannot be played: refused before the node starts, one line, exit 1.
rec_refused() {  # LABEL FILE FORMAT PATTERN
    # A refusal ends at once; a container still running after 120 s is a hang (the check passed the file and the
    # node plays it, or the check itself blocks): it fails here, with its log, instead of holding the job.
    local ref="$REC-refused-$1"
    set +e
    timeout 120 docker run --rm --name "$ref" "${NONET[@]}" -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=carbon \
        -e "RECORDING_FILE=/var/lib/metrolla/recordings/$2" -e "RECORDING_FORMAT=$3" "$IMAGE" \
        > "$WORK/$1.out" 2> "$WORK/$1.err"
    local code=$?
    set -e
    if [[ $code -eq 124 ]]; then
        echo "$1: still running after 120 s; its output so far:"
        tail -n 20 "$WORK/$1.out" "$WORK/$1.err" || true
        docker rm -f "$ref" >/dev/null 2>&1 || true
    fi
    cat "$WORK/$1.err"
    expect "$1: refused, exit 1 (got $code), one line naming the variable, the node not started" \
        bash -c "[[ $code -eq 1 ]] && test \$(wc -l < '$WORK/$1.err') = 1 && grep -Eq \"$4\" '$WORK/$1.err' && ! grep -q 'Playing recording' '$WORK/$1.out' '$WORK/$1.err'"
}
rec_refused not-vynt capture.pcap vynt "refusing to start: RECORDING_FILE='/var/lib/metrolla/recordings/capture.pcap' is not a .vynt recording: the file is a pcap capture"
rec_refused pcap-format capture.pcap pcap "refusing to start: RECORDING_FORMAT='pcap' is not supported by this image: .*accepted: vynt"
rec_refused missing nothing.vynt vynt "refusing to start: RECORDING_FILE='/var/lib/metrolla/recordings/nothing.vynt' does not exist"
set +e
docker run --rm "${NONET_NO_STATE[@]}" -v "$WORK/rec:/run/metrolla/recording-state:ro" \
    -e METROLLA_DRIVER_CONTRACT=1 -e LIDAR_MODEL=carbon -e RECORDING_FORMAT=vynt \
    -e RECORDING_FILE=/var/lib/metrolla/recordings/loop.vynt \
    -e RECORDING_STATE_FILE=/run/metrolla/recording-state/east.json "$IMAGE" > "$WORK/ro-state.out" 2>&1
code=$?
set -e
expect "a state directory that cannot be written: refused, exit 1 (got $code), the node not started" \
    bash -c "[[ $code -eq 1 ]] && grep -q \"refusing to start: RECORDING_STATE_FILE='/run/metrolla/recording-state/east.json' cannot be written\" '$WORK/ro-state.out' && ! grep -q 'Playing recording' '$WORK/ro-state.out'"

# 6e. Recordings cut short (a writer that crashed, a full disk). voyant-api 1.0.1 does not refuse
# them: it warns "Recording ends mid-entry ... playing back the complete entries only" and plays the
# whole frames, on amd64 and arm64 alike. So the start-up check passes them and the node publishes
# the whole frames only, never the cut one. Played once, so the count is exact.
rec_cut() {  # NAME WHOLE-FRAMES
    rec_start "$1" -e RECORDING_LOOP=0 -e "RECORDING_STATE_FILE=/run/metrolla/recording-state/$1.json"
    for _ in $(seq 1 60); do
        grep -qs '"ended"' "$WORK/state/$1.json" && break
        sleep 1
    done
    sleep 1  # the node logs its end lines just after it writes the ended state
    docker logs "$REC" > "$WORK/$1.log" 2>&1 || true
    tail -n 4 "$WORK/$1.log"
    expect "$1: voyant-api's warning, the $2 whole frame(s) published once, the node up and idle" \
        bash -c "grep -q 'Recording ends mid-entry' '$WORK/$1.log' && grep -qx 'recording ended (played once)' '$WORK/$1.log' && grep -qF '[+] $2 frames published; staying up and idle' '$WORK/$1.log' && test \"\$(docker inspect -f '{{.State.Running}}' '$REC')\" = true"
    docker rm -f "$REC" >/dev/null
}
rec_cut cut-early 1
rec_cut cut-late 29

if [[ $FAILED -ne 0 ]]; then
    for log in rec-loop rec-once; do
        if [[ -f "$WORK/$log.log" ]]; then echo "== $log log"; cat "$WORK/$log.log"; fi
    done
    echo "SMOKE: FAILED" >&2
    exit 1
fi
echo "SMOKE: all checks passed"
