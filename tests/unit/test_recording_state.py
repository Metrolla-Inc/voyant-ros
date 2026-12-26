"""Unit tier: the pacer and the playback-state writer of the node's file mode
(include/voyant_ros/recording_playback.hpp: C++, standard library only), compiled with the host's
C++ compiler and driven by tests/unit/cpp/recording_playback_test.cpp; and what the node's file
mode (src/recording_playback.cpp, src/sensor_driver.cpp) does with them, read from the source."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HEADER = REPO / "include" / "voyant_ros" / "recording_playback.hpp"
PLAYBACK = (REPO / "src" / "recording_playback.cpp").read_text()
DRIVER = (REPO / "src" / "sensor_driver.cpp").read_text()
DRIVER_HPP = (REPO / "include" / "voyant_ros" / "sensor_driver.hpp").read_text()
STARTED = "2026-12-08T11:12:04Z"


@pytest.fixture(scope="module")
def binary(tmp_path_factory):
    compiler = shutil.which("g++") or shutil.which("c++")
    if compiler is None:
        pytest.fail("no C++ compiler (g++) on this runner: the pacer and state writer cannot be tested")
    out = tmp_path_factory.mktemp("cpp") / "recording_playback_test"
    subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(REPO / "include"),
                    str(REPO / "tests/unit/cpp/recording_playback_test.cpp"), "-o", str(out)], check=True)
    return out


@pytest.fixture(scope="module")
def steps(binary, tmp_path_factory):
    directory = tmp_path_factory.mktemp("state")
    state = directory / "east.json"
    run = subprocess.run([str(binary), str(state)], check=True, capture_output=True, text=True)
    lines = {line.split(" ", 1)[0]: line.split(" ", 1)[1] for line in run.stdout.splitlines()}
    return lines, run.stderr, directory, state


def test_header_needs_only_the_standard_library():
    includes = re.findall(r"#include [<\"]([^>\"]+)[>\"]", HEADER.read_text())
    assert includes and all("/" not in i or i.startswith("sys/") for i in includes), includes
    assert not any(i.startswith(("rclcpp", "voyant", "carbon")) for i in includes)


# ---- pacing --------------------------------------------------------------------------------------

def test_frames_are_due_at_their_recorded_spacing(steps):
    """Read instantly, a 10 Hz recording is still published every 0.1 s (a = a new anchor)."""
    assert steps[0]["paced-ms"] == "0a 100 200 300 400 500"


def test_the_loop_seam_is_one_frame_period_after_the_last_frame(steps):
    assert steps[0]["seam-ms"] == "600a"
    assert steps[0]["after-seam-ms"] == "700"
    assert steps[0]["seam-25hz-ms"] == "80"  # the recording's own spacing (40 ms), not 0.1 s


def test_a_recorded_gap_is_not_waited_out(steps):
    """30 s without frames in the recording (a paused recorder): the next frame follows at once."""
    assert steps[0]["gap-ms"] == "800a"


def test_no_burst_after_falling_behind(steps):
    """Reading 2 s late (a slow disk): due now, and the frames after it at the recorded spacing
    from there, not all at once to catch up."""
    assert steps[0]["late-ms"] == "2900a"
    assert steps[0]["after-late-ms"] == "3000"


# ---- RECORDING_STAMPS=now --------------------------------------------------------------------------

def test_host_stamps_keep_the_recorded_spacing_across_the_seam(steps):
    """Two plays of a three-frame 10 Hz recording: host-clock stamps 0.1 s apart, the second play
    continuing after the first (the recorded time went back 0.2 s there)."""
    assert steps[0]["host-stamps"] == "0 100 200 300 400 500"
    assert steps[0]["host-stamps-forward"] == "1"


def test_host_stamps_never_go_backwards_when_the_clock_is_stepped(steps):
    assert steps[0]["clock-stepped-back"] == "1"
    assert steps[0]["clock-stepped-forward-ms"] == "10000"  # and follow the clock again


# ---- the state file --------------------------------------------------------------------------------

def test_state_file_sequence(steps):
    lines, _, directory, state = steps
    assert lines["no-loop-yet"] == "none"  # nothing before a loop: the contract wrote the first state
    assert json.loads(lines["after-loop-1"]) == {"state": "playing", "loops_done": 1,
                                                 "started_at": STARTED}
    assert json.loads(lines["rate-limited"])["loops_done"] == 1  # at most once a second
    assert json.loads(lines["after-a-second"])["loops_done"] == 3
    assert json.loads(lines["ended"]) == {"state": "ended", "loops_done": 4, "started_at": STARTED,
                                          "ended_at": "2026-12-08T11:12:04Z"}
    assert lines["still-ended"] == lines["ended"]  # nothing is written after the end
    assert lines["rfc3339"] == "1970-01-01T00:00:00Z"
    assert sorted(p.name for p in directory.iterdir()) == ["east.json"]  # no temporary file left
    assert oct(state.stat().st_mode & 0o777) == "0o644"
    assert state.read_text().endswith("}\n")


def test_unwritable_state_file_is_reported_once_and_does_not_stop(steps):
    lines, err, _, _ = steps
    assert lines["unwritable"] == "ok" and lines["no-path"] == "ok"
    assert err.count("cannot write the recording state file /nonexistent-directory/east.json") == 1


def test_state_file_is_written_atomically():
    text = HEADER.read_text()
    assert "fsync(fileno(out))" in text and "std::rename(tmp.c_str(), path_.c_str())" in text
    assert 'dir + "/." + base' in text  # the temporary file is in the same directory


def test_state_file_in_a_read_only_directory(binary, tmp_path):
    if os.getuid() == 0:
        pytest.skip("root writes anywhere")
    directory = tmp_path / "ro"
    directory.mkdir()
    directory.chmod(0o555)
    run = subprocess.run([str(binary), str(directory / "east.json")], capture_output=True, text=True)
    directory.chmod(0o755)
    assert run.returncode == 0
    assert run.stderr.count("cannot write the recording state file") == 2  # once per writer
    assert list(directory.iterdir()) == []


# ---- the node's file mode, from the source ------------------------------------------------------------

def test_file_mode_is_off_by_default_and_makes_no_client():
    """recording_file is empty by default (a live sensor, as before); with it set the node never
    reaches initialize(), the only place a CarbonClient is made."""
    assert 'this->declare_parameter<std::string>("recording_file", "");' in DRIVER
    assert 'this->declare_parameter<bool>("recording_loop", true);' in DRIVER
    assert 'this->declare_parameter<std::string>("recording_stamps", "now");' in DRIVER
    assert 'this->declare_parameter<std::string>("recording_state_file", "");' in DRIVER
    constructor = DRIVER[DRIVER.index("VoyantSensorDriver::VoyantSensorDriver()"):
                         DRIVER.index("VoyantSensorDriver::~VoyantSensorDriver()")]
    assert re.search(r"if\(!from_recording\)\s*\{\s*initialize\(\);\s*\}", constructor)
    assert re.search(r"if\(from_recording\)\s*\{\s*playRecording\(\);\s*\}\s*else\s*\{\s*"
                     r"publishPointCloud\(\);\s*\}", constructor)
    assert DRIVER.count("std::make_shared<CarbonClient>") == 1
    assert "make_shared<CarbonClient>" in DRIVER[DRIVER.index("void VoyantSensorDriver::initialize()"):
                                                  DRIVER.index("VoyantSensorDriver::pointDatatoRosMsg")]
    assert "CarbonClient>" not in PLAYBACK and "CarbonConfig" not in PLAYBACK
    assert "client_" not in PLAYBACK


def test_file_mode_publishes_through_the_live_conversion():
    """Parity by construction: the same publishers, the same frame-to-cloud and metadata code."""
    assert "points_pub->publish(cloud_msg);" in PLAYBACK and "metadata_pub->publish(metadata);" in PLAYBACK
    assert "convertFrameToPointCloud2(frame, convert)" in PLAYBACK
    assert "deviceMetadataFromFrame(frame, config_)" in PLAYBACK
    assert "create_publisher" not in PLAYBACK  # the constructor's, shared with live
    assert "void playRecording();" in DRIVER_HPP


def test_file_mode_paces_itself_and_stops_on_a_signal():
    assert "VoyantPlayback player(0.0, rec.loop, config_.diagnostic_mode);" in PLAYBACK
    assert "CarbonClient::setupSignalHandling(SIGTERM);" in PLAYBACK
    assert "CarbonClient::setupSignalHandling(SIGINT);" in PLAYBACK
    assert "std::chrono::milliseconds(50)" in PLAYBACK  # a wait is a stop check at least this often


def test_single_play_stays_up_and_says_so_once():
    assert PLAYBACK.count('std::cerr << "recording ended (played once)" << std::endl;') == 1
    end = PLAYBACK[PLAYBACK.index("state.ended(1);"):]
    assert re.search(r"while\(!stopRequested\(\)\)\s*\{\s*std::this_thread::sleep_for", end)


def test_a_file_that_cannot_be_read_ends_the_node_with_an_error():
    """main() exits 1 on an exception (src/main.cpp): the node never plays on after a read error
    and never runs with a recording that holds no frame."""
    for message in ("cannot play recording_file", "error reading recording_file", "holds no frame"):
        assert re.search(r"throw std::runtime_error\(\"[^;]*" + message, PLAYBACK), message
