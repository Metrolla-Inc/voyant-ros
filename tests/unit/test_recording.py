"""Unit tier: recording playback in the contract (docker/voyant_env.py): every RECORDING_*
variable and combination, each refusal, the start-up check of the file (tiny files built here; the
library's part through a stand-in for voyant_recording_probe), the recording render, the
live/recording parity, the state file and the run command."""

from __future__ import annotations

import json
import os
import re
import stat
import struct
from pathlib import Path

import pytest
import yaml

import voyant_env as v
from contract_run import REPO, run

REC = "/var/lib/metrolla/recordings/"
STATE = "/run/metrolla/recording-state/"
SENSOR = {"LIDAR_MODEL": "carbon", "SENSOR_IP": "192.168.1.128", "HOST_IP": "192.168.1.100/24",
          "SENSOR_ID": "east", "FRAME_ID": "east_lidar", "POINTCLOUD_TOPIC": "points",
          "DATA_PORT": "5700", "TIME_MODE": "sensor"}
RECORDING = {"RECORDING_FILE": REC + "east.vynt", "RECORDING_FORMAT": "vynt"}
BASE = {"LIDAR_MODEL": "carbon", **RECORDING}
FIXTURES = REPO / "tests" / "fixtures" / "recordings"

# What voyant_recording_probe prints for a good recording (src/recording_probe.cpp).
PROBE_OK = {"ok": True, "api_version": "1.0.1", "frames_read": 20, "end_of_file": False,
            "points": 21504, "device_id": "CAR-30-005", "carries_state": True,
            "first_stamp_ns": 1767739698012889101, "last_stamp_ns": 1767739699912889101,
            "period_ns": 100000000}


def no_route(sensor_ip: str, port: int) -> str:
    raise AssertionError("a recording must not look up a route to a sensor")


def parse(**changes):
    env = dict(BASE)
    for key, value in changes.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return v.parse(env, route=no_route)


def refused(**changes) -> list[str]:
    with pytest.raises(v.Refused) as info:
        parse(**changes)
    return info.value.problems


@pytest.fixture
def recordings(tmp_path, monkeypatch):
    """A directory standing in for /var/lib/metrolla/recordings/, with a good east.vynt (the magic
    and some bytes: only the magic is read outside the image)."""
    root = tmp_path / "recordings"
    root.mkdir()
    (root / "east.vynt").write_bytes(b"VYNT" + bytes(60))
    monkeypatch.setattr(v, "RECORDINGS_FS_ROOT", str(root) + "/")
    monkeypatch.setattr(v, "run_probe", lambda path: None)  # no library outside the image
    return root


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr(v, "STATE_FS_ROOT", str(root) + "/")
    return root


# ---- variables: accepted values and defaults ------------------------------------------------------

def test_minimal_recording():
    s = parse()
    rec = s.recording
    assert (rec.file, rec.format, rec.loop, rec.stamps, rec.state_file) == \
        (REC + "east.vynt", "vynt", True, "now", None)
    assert s.sensor_ip is None  # SENSOR_IP is optional with a recording
    assert (s.frame_id, s.resolved_topic, s.namespace) == ("voyant_sensor", "/point_cloud", "/")


def test_live_has_no_recording():
    assert v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2"}).recording is None


def test_no_route_is_looked_up_for_a_recording():
    """Live looks up the host's address towards SENSOR_IP when HOST_IP is unset; a recording
    contacts nothing (and has no network to ask), also when SENSOR_IP is given."""
    assert parse(SENSOR_IP="192.168.1.128").interface_address == "0.0.0.0"
    assert parse().interface_from.startswith("HOST_IP unset: no route is looked up")
    assert parse(HOST_IP="192.168.1.100/24", SENSOR_IP="192.168.1.128").interface_address == \
        "192.168.1.100"


@pytest.mark.parametrize("path", ["east.vynt", "site_1/2026-12-08/run-3.vynt", "a", "A.B-c_d.vynt",
                                  "x" * (255 - len(REC))])
def test_recording_file_paths(path):
    assert parse(RECORDING_FILE=REC + path).recording.file == REC + path


@pytest.mark.parametrize("value", ["vynt", "VYNT", "Vynt"])
def test_recording_format(value):
    assert parse(RECORDING_FORMAT=value).recording.format == "vynt"


@pytest.mark.parametrize("value,loop", [("1", True), ("0", False)])
def test_recording_loop(value, loop):
    assert parse(RECORDING_LOOP=value).recording.loop is loop


@pytest.mark.parametrize("value,stamps", [("now", "now"), ("NOW", "now"), ("recorded", "recorded"),
                                          ("Recorded", "recorded")])
def test_recording_stamps(value, stamps):
    assert parse(RECORDING_STAMPS=value).recording.stamps == stamps


@pytest.mark.parametrize("name", ["east.json", "a.json", "east-2.site_1.json", "x" * 123 + ".json"])
def test_recording_state_file(name):
    assert parse(RECORDING_STATE_FILE=STATE + name).recording.state_file == STATE + name


def test_sensor_settings_are_still_checked_with_a_recording():
    assert "SENSOR_IP='nope' is not an IPv4 address" in refused(SENSOR_IP="nope")[0]
    assert "HOST_IP" in refused(HOST_IP="300.1.1.1")[0]
    assert "DATA_PORT" in refused(DATA_PORT="80")[0]
    assert parse(TIME_MODE="host").time_mode == "host"


# ---- variables: refusals ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["east.vynt", "/tmp/east.vynt", "/var/lib/metrolla/east.vynt",
                                   "/var/lib/metrolla/recordings", REC, REC + "../etc/passwd",
                                   REC + "a/../b.vynt", REC + "./a.vynt", REC + "a/./b.vynt",
                                   REC + "a//b.vynt", REC + "a b.vynt", REC + "a;b.vynt",
                                   REC + "a$b.vynt", REC + "é.vynt", REC + "a.vynt/",
                                   REC + "a.vynt\n"])
def test_recording_file_path_refused(value):
    (problem,) = refused(RECORDING_FILE=value)
    assert problem.startswith("RECORDING_FILE=") and "is not a file path this image reads" in problem
    assert "without '.' or '..' components" in problem and REC + "east.vynt" in problem


def test_recording_file_too_long():
    (problem,) = refused(RECORDING_FILE=REC + "x" * (256 - len(REC)))
    assert problem == "RECORDING_FILE is 256 characters long; accepted: a path of at most 255 characters"


def test_recording_format_is_required():
    assert refused(RECORDING_FORMAT=None) == [
        "RECORDING_FORMAT is not set; accepted with RECORDING_FILE: vynt"]


@pytest.mark.parametrize("value", ["pcap", "PCAP", "pcapng", "PcapNG"])
def test_capture_formats_are_refused_by_name(value):
    """The driver has no reader for a capture of the Carbon's UDP stream (voyant-api's client
    reads its own socket only): refused by name with why and what to use."""
    (problem,) = refused(RECORDING_FORMAT=value, RECORDING_FILE=REC + "east.pcap")
    assert problem.startswith(f"RECORDING_FORMAT='{value}' is not supported by this image: the "
                              "driver has no reader for a capture of the Carbon's UDP stream")
    assert "writes .vynt" in problem and problem.endswith("; accepted: vynt")


@pytest.mark.parametrize("value", ["mf4", "idc", "bin", "mcap", "vynt2", "v", "1"])
def test_unknown_format_refused(value):
    (problem,) = refused(RECORDING_FORMAT=value)
    assert problem.startswith(f"RECORDING_FORMAT='{value}' is not a recording format this image "
                              "reads; accepted: vynt")


@pytest.mark.parametrize("value", ["2", "true", "yes", "on", "-1", "01", "loop"])
def test_recording_loop_refused(value):
    (problem,) = refused(RECORDING_LOOP=value)
    assert problem.startswith(f"RECORDING_LOOP='{value}' is not 1 or 0; accepted: 1 (")


@pytest.mark.parametrize("value", ["host", "sensor", "file", "wall", "1", "nowish"])
def test_recording_stamps_refused(value):
    (problem,) = refused(RECORDING_STAMPS=value)
    assert problem.startswith(f"RECORDING_STAMPS='{value}' is not now or recorded; accepted: now (")
    assert "recorded (the frames' own recorded time)" in problem


@pytest.mark.parametrize("value", [REC + "east.json", "", "east.json"])
def test_recording_metadata_is_refused(value):
    """A .vynt recording needs no side file; the variable is known and refused, also empty."""
    (problem,) = refused(RECORDING_METADATA=value)
    assert problem.startswith(f"RECORDING_METADATA='{value}' is not supported by this image; "
                              "accepted: unset.")
    assert "needs no side file" in problem


def test_recording_metadata_is_refused_without_a_recording_too():
    with pytest.raises(v.Refused) as info:
        v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2",
                 "RECORDING_METADATA": REC + "east.json"})
    assert info.value.problems[0].startswith("RECORDING_METADATA=")


@pytest.mark.parametrize("value", ["/tmp/east.json", STATE + "east.txt", STATE + "a/east.json",
                                   STATE + "../east.json", STATE + ".json", STATE + ".east.json",
                                   STATE + "east .json", "east.json", STATE,
                                   STATE + "x" * 124 + ".json"])
def test_recording_state_file_refused(value):
    (problem,) = refused(RECORDING_STATE_FILE=value)
    assert problem.startswith("RECORDING_STATE_FILE=") and \
        "is not a state file path this image writes" in problem
    assert STATE + "east.json" in problem


@pytest.mark.parametrize("name,value", [("RECORDING_FORMAT", "vynt"), ("RECORDING_LOOP", "1"),
                                        ("RECORDING_STAMPS", "now"),
                                        ("RECORDING_STATE_FILE", STATE + "east.json")])
def test_companions_are_refused_without_a_recording_file(name, value):
    with pytest.raises(v.Refused) as info:
        v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2", name: value})
    assert info.value.problems == [f"{name}='{value}' is set without RECORDING_FILE; accepted: "
                                   "unset, or together with RECORDING_FILE"]


@pytest.mark.parametrize("name", ["RECORDING_FILE", "RECORDING_FORMAT", "RECORDING_LOOP",
                                  "RECORDING_STAMPS", "RECORDING_STATE_FILE"])
def test_empty_values_refused(name):
    problems = refused(**{name: ""})
    assert problems[0].startswith(f"{name} is set but empty; accepted: ")


def test_sensor_ip_is_required_without_a_recording():
    with pytest.raises(v.Refused) as info:
        v.parse({"LIDAR_MODEL": "carbon"})
    assert info.value.problems[0].startswith("SENSOR_IP is not set")


@pytest.mark.parametrize("name,hint", [("RECORDING_FIEL", "RECORDING_FILE"),
                                       ("RECORDING_PATH", "RECORDING_FILE"),
                                       ("RECORDING_FORMT", "RECORDING_FORMAT"),
                                       ("RECORDING_LOOPS", "RECORDING_LOOP"),
                                       ("RECORDING_TIMESTAMPS", "RECORDING_STAMPS"),
                                       ("RECORDING_STAMP", "RECORDING_STAMPS"),
                                       ("RECORDING_STATE", "RECORDING_STATE_FILE"),
                                       ("RECORDING_REPEAT", "RECORDING_LOOP")])
def test_unknown_recording_variables_are_refused_with_the_name_meant(name, hint):
    (problem,) = refused(**{name: "1"})
    assert problem.startswith(f"{name} is not a variable this image knows (did you mean {hint}?)")
    assert "RECORDING_FILE, RECORDING_FORMAT, RECORDING_LOOP, RECORDING_STAMPS, " \
           "RECORDING_METADATA, RECORDING_STATE_FILE" in problem


def test_any_recording_prefix_is_strict():
    assert refused(RECORDING_X="1")[0].startswith("RECORDING_X is not a variable this image knows")


def test_every_recording_problem_at_once():
    problems = refused(RECORDING_FILE="east.vynt", RECORDING_FORMAT="pcap", RECORDING_LOOP="x",
                       RECORDING_STAMPS="x", RECORDING_METADATA="x", RECORDING_STATE_FILE="x",
                       RECORDING_OTHER="x")
    assert [p.split("=")[0].split(" ")[0] for p in problems] == [
        "RECORDING_FILE", "RECORDING_FORMAT", "RECORDING_LOOP", "RECORDING_STAMPS",
        "RECORDING_METADATA", "RECORDING_STATE_FILE", "RECORDING_OTHER"]


# ---- the file, before the driver starts ------------------------------------------------------------

def inspect_file(recordings, name: str, data: bytes | None, probe=None):
    if data is not None:
        (recordings / name).write_bytes(data)
    return v.inspect_recording(REC + name, probe)


def test_the_vynt_magic_is_four_bytes():
    assert v.VYNT_MAGIC == b"VYNT" == bytes.fromhex("56594e54")


def test_good_file_without_the_library(recordings):
    problems, facts = inspect_file(recordings, "east.vynt", None)
    assert problems == []
    assert facts == {"bytes": 64, "magic": "VYNT", "library_check": False}


def test_good_file_with_the_library(recordings):
    seen = []
    problems, facts = inspect_file(recordings, "east.vynt", None,
                                   lambda path: seen.append(path) or dict(PROBE_OK))
    assert problems == [] and seen == [str(recordings / "east.vynt")]
    assert facts == {
        "bytes": 64, "magic": "VYNT", "library_check": True, "written_by_api": "1.0.1",
        "frames_read": 20, "whole_file_read": False, "points_in_first_frame": 21504,
        "device_id": "CAR-30-005", "carries_sensor_state": True,
        "first_frame_time": "1767739698.012889101", "frame_period_s": 0.1}


def test_missing_file(recordings):
    (problem,), facts = inspect_file(recordings, "nope.vynt", None)
    assert problem.startswith(f"RECORDING_FILE='{REC}nope.vynt' does not exist; accepted: a .vynt "
                              "recording written by voyant-api 1.0 or later mounted at " + REC)
    assert facts == {}


def test_directory_is_refused(recordings):
    (recordings / "dir.vynt").mkdir()
    (problem,), _ = inspect_file(recordings, "dir.vynt", None)
    assert "is not a regular file" in problem


def test_link_out_of_the_directory_is_refused(recordings, tmp_path):
    outside = tmp_path / "outside.vynt"
    outside.write_bytes(b"VYNT" + bytes(60))
    (recordings / "link.vynt").symlink_to(outside)
    (problem,), _ = inspect_file(recordings, "link.vynt", None)
    assert problem == f"RECORDING_FILE='{REC}link.vynt' is a link out of {REC}; accepted: a file inside it"


def test_link_inside_the_directory_is_read(recordings):
    (recordings / "alias.vynt").symlink_to(recordings / "east.vynt")
    assert inspect_file(recordings, "alias.vynt", None)[0] == []


def test_unreadable_file(recordings):
    if os.getuid() == 0:
        pytest.skip("root reads anything")
    (recordings / "east.vynt").chmod(0)
    (problem,), _ = inspect_file(recordings, "east.vynt", None)
    assert "cannot be read (Permission denied) as uid" in problem and "mode 0644" in problem


@pytest.mark.parametrize("data,found", [
    (b"", "the file is 0 bytes long"),
    (b"VYN", "the file is 3 bytes long"),
    (struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1), "the file is a pcap capture"),
    (struct.pack(">IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1), "the file is a pcap capture"),
    (struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 1), "the file is a pcap capture"),
    (struct.pack(">IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 1), "the file is a pcap capture"),
    (struct.pack("<II", 0x0A0D0D0A, 28) + bytes(20), "the file is a pcapng capture"),
    (b"\x89MCAP0\r\n" + bytes(20), "the file is an MCAP bag"),
    (b"vynt" + bytes(60), "the file starts with 76796e74"),
    (b"\x00\x00\x00\x00VYNT", "the file starts with 00000000"),
    (b"timestamp,x,y,z\n", "the file starts with 74696d65"),
])
def test_wrong_magic_is_refused(recordings, data, found):
    """Not a .vynt file: refused before the library is asked, with what the file is and how an
    older recording is converted."""
    asked = []
    (problem,), facts = inspect_file(recordings, "other.vynt", data, lambda p: asked.append(p))
    assert problem.startswith(f"RECORDING_FILE='{REC}other.vynt' is not a .vynt recording: {found}, "
                              "a .vynt file starts with 56594e54 ('VYNT'); accepted: a .vynt "
                              "recording written by voyant-api 1.0 or later")
    assert "voyant_recording_migrate --input FILE" in problem
    assert asked == [] and facts == {}


@pytest.mark.parametrize("error", [
    "Recording is in the pre-v1.0.0 format. Convert it with: voyant_recording_migrate --input x",
    "the recording holds no frame",
    "error reading frame 3: unexpected end of file",
])
def test_what_the_library_does_not_play_is_refused_with_its_message(recordings, error):
    (problem,), facts = inspect_file(recordings, "east.vynt", None,
                                     lambda path: {"ok": False, "error": error})
    assert problem.startswith(f"RECORDING_FILE='{REC}east.vynt' cannot be played: voyant-api says: "
                              f"{error}; accepted: a .vynt recording written by voyant-api 1.0 or "
                              "later, holding point-cloud frames")
    assert facts == {}


def test_inspect_fills_the_settings(recordings):
    s = parse()
    assert v.inspect(s, lambda path: dict(PROBE_OK)) == []
    assert s.recording.facts["frames_read"] == 20
    live = v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2"})
    assert v.inspect(live) == []


# ---- voyant_recording_probe, as the script runs it ---------------------------------------------------

def fake_tool(tmp_path, monkeypatch, body: str) -> Path:
    tool = tmp_path / "voyant_recording_probe"
    tool.write_text("#!/bin/sh\n" + body)
    tool.chmod(0o755)
    monkeypatch.setattr(v, "PROBE_TOOL", str(tool))
    return tool


def test_probe_is_not_run_where_the_tool_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(v, "PROBE_TOOL", str(tmp_path / "missing"))
    assert v.run_probe("/x.vynt") is None


def test_probe_reads_the_last_json_line(monkeypatch, tmp_path):
    """The library prints its own start lines on stdout before the tool's JSON."""
    fake_tool(tmp_path, monkeypatch,
              'echo "Starting playback as fast as possible..."\necho "(Press Ctrl+C to stop)"\n'
              'echo "args $1 $2" >&2\n'
              "echo '" + json.dumps(PROBE_OK) + "'\n")
    assert v.run_probe("/x.vynt") == PROBE_OK


def test_probe_is_given_the_file_and_the_frame_limit(monkeypatch, tmp_path):
    fake_tool(tmp_path, monkeypatch, 'echo "{\\"ok\\": false, \\"error\\": \\"$1 $2\\"}"\nexit 1\n')
    assert v.run_probe("/x.vynt") == {"ok": False, "error": "/x.vynt 20"}


@pytest.mark.parametrize("body,error", [
    ("echo oops >&2\nexit 3\n", "voyant_recording_probe exited 3: oops"),
    ("exit 139\n", "voyant_recording_probe exited 139: no output"),
    ("echo '{not json'\n", "voyant_recording_probe exited 0: no output"),
    ("echo '{\"frames\": 3}'\n", "voyant_recording_probe exited 0: no output"),
])
def test_probe_that_does_not_answer_is_a_refusal(monkeypatch, tmp_path, body, error):
    fake_tool(tmp_path, monkeypatch, body)
    assert v.run_probe("/x.vynt") == {"ok": False, "error": error}


def test_probe_that_hangs_is_a_refusal(monkeypatch, tmp_path):
    fake_tool(tmp_path, monkeypatch, "sleep 30\n")
    monkeypatch.setattr(v, "PROBE_TIMEOUT_S", 0.5)
    found = v.run_probe("/x.vynt")
    assert found["ok"] is False and "did not read its first frames" in found["error"]


# ---- render ------------------------------------------------------------------------------------------

def params_of(text: str) -> dict:
    return yaml.safe_load(text)["/**"]["ros__parameters"]


def test_recording_render(recordings):
    s = parse(SENSOR_ID="east", RECORDING_STATE_FILE=STATE + "east.json")
    assert v.inspect(s, lambda path: dict(PROBE_OK)) == []
    text = v.render(s)
    params = params_of(text)
    assert params["recording_file"] == REC + "east.vynt"
    assert params["recording_loop"] is True and params["recording_stamps"] == "now"
    assert params["recording_state_file"] == STATE + "east.json"
    assert "RECORDING_FILE /var/lib/metrolla/recordings/east.vynt (vynt, in a loop): the node plays " \
           "the file and contacts no sensor" in text
    assert "# RECORDING_STAMPS now: clouds are stamped with this host's clock" in text
    assert f"# RECORDING_STATE_FILE {STATE}east.json: playback state" in text
    assert "# Found: a recording written by voyant-api 1.0.1, device CAR-30-005, 21504 points in " \
           "the first frame, frames 0.100 s apart (the first 20 frames read), 64 bytes" in text
    assert "SENSOR_IP" not in text.split("\n")[1]  # no sensor is named when none is given


def test_recording_render_once_recorded_no_state(recordings):
    s = parse(RECORDING_LOOP="0", RECORDING_STAMPS="recorded")
    assert v.inspect(s) == []
    text = v.render(s)
    params = params_of(text)
    assert params["recording_loop"] is False and params["recording_stamps"] == "recorded"
    assert "recording_state_file" not in params  # rendered only when set
    assert "played once, then the node stays up and publishes nothing" in text
    assert "# RECORDING_STAMPS recorded: clouds carry the frames' own recorded time" in text
    assert "# RECORDING_STATE_FILE unset: no state file" in text
    assert "# Found: the .vynt magic, 64 bytes (voyant-api's own check runs in the image only)" in text


def test_whole_file_read_is_said(recordings):
    s = parse()
    v.inspect(s, lambda path: dict(PROBE_OK, frames_read=12, end_of_file=True))
    assert "(the whole file: 12 frames read)" in v.render(s)


def test_live_render_has_no_recording_parameter():
    text = v.render(v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2"}))
    assert "recording" not in text.lower()
    assert set(params_of(text)) == {p[0] for p in v.parameters(v.parse(
        {"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2"}))}


def test_recording_parameters_are_the_ones_the_node_declares():
    source = (REPO / "src" / "sensor_driver.cpp").read_text()
    declared = v.declared_parameters(source)
    assert {k: declared[k] for k in v.RECORDING_PARAMETERS} == v.RECORDING_PARAMETERS
    s = parse(RECORDING_STATE_FILE=STATE + "east.json")
    assert {p[0]: p[1] for p in v.recording_parameters(s)} == v.RECORDING_PARAMETERS
    assert v.contract_problems(source) == []


def test_contract_problems_on_a_renamed_recording_parameter():
    source = (REPO / "src" / "sensor_driver.cpp").read_text().replace(
        '"recording_loop"', '"recording_repeat"')
    problems = v.contract_problems(source)
    assert "the node declares recording_loop as None, the contract sets a bool with a recording" \
        in problems
    assert "the node declares recording_repeat, which the contract does not set" in problems


# ---- parity: a recording replays exactly as live -------------------------------------------------------

RECORDING_ONLY = {"recording_file", "recording_loop", "recording_stamps", "recording_state_file"}


@pytest.mark.parametrize("sensor", [
    SENSOR,
    {"LIDAR_MODEL": "voyant-carbon", "SENSOR_IP": "10.20.0.20", "HOST_IP": "10.20.0.100"},
    {**SENSOR, "TIME_MODE": "host", "POINTCLOUD_TOPIC": "/site/dock/points", "SENSOR_ID": "dock_2"},
])
@pytest.mark.parametrize("extra", [
    {}, {"RECORDING_LOOP": "0", "RECORDING_STAMPS": "recorded",
         "RECORDING_STATE_FILE": STATE + "east.json"}])
def test_recording_renders_every_live_setting_identically(sensor, extra):
    """Owner ruling: a recording replays exactly as live. The same sensor rendered live and with
    a recording: every parameter, the topic, the namespace, the frame and the exec line are equal;
    the only differences are the recording-only parameters."""
    live = v.parse(dict(sensor), route=no_route)
    recording = v.parse({**sensor, **RECORDING, **extra}, route=no_route)
    live_params = params_of(v.render(live))
    recording_params = params_of(v.render(recording))
    assert set(recording_params) - set(live_params) <= RECORDING_ONLY
    assert set(live_params) <= set(recording_params)
    assert {k: recording_params[k] for k in live_params} == live_params
    assert v.parameters(live) == v.parameters(recording)
    assert v.node_argv(live) == v.node_argv(recording)
    a, b = v.describe(live), v.describe(recording)
    different = {k for k in a if a[k] != b[k]}
    assert different == {"parameters", "recording", "sources"}
    assert {k for k in b["sources"] if a["sources"][k] != b["sources"][k]} <= \
        {"RECORDING_FILE", "RECORDING_FORMAT", "RECORDING_LOOP", "RECORDING_STAMPS",
         "RECORDING_STATE_FILE"}


def test_parity_exceptions_without_a_sensor_address():
    """Without HOST_IP live asks the system for the route to the sensor; a recording does not, and
    without SENSOR_IP there is no register address: those two (which the node does not read with a
    recording) are the only other differences."""
    live = v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "192.168.1.128"},
                   route=lambda ip, port: "192.168.1.100")
    recording = parse()
    a, b = params_of(v.render(live)), params_of(v.render(recording))
    assert {k for k in a if a[k] != b[k]} == {"interface_address"}
    assert b["interface_address"] == "0.0.0.0"
    assert b["fpga_target_address"] == "192.168.1.128:1234"  # voyant-api's default, not contacted
    assert "SENSOR_IP unset: voyant-api's default, not contacted (a recording)" in v.render(recording)


def test_the_node_does_not_read_the_client_parameters_with_a_recording():
    """What makes the two exceptions above harmless: every client parameter is read in
    initialize(), which a recording never reaches (tests/unit/test_recording_state.py)."""
    source = (REPO / "src" / "sensor_driver.cpp").read_text()
    initialize = source[source.index("void VoyantSensorDriver::initialize()"):
                        source.index("VoyantSensorDriver::pointDatatoRosMsg")]
    for setter in ("setBindAddr", "setGroupAddr", "setInterfaceAddr", "setFpgaTargetAddr",
                   "setStreamTransport", "setObserverOnly"):
        assert source.count(setter) == 1 and setter in initialize


# ---- describe, check -----------------------------------------------------------------------------------

def test_describe_recording(recordings):
    s = parse(RECORDING_STATE_FILE=STATE + "east.json")
    v.inspect(s)
    d = v.describe(s)
    assert d["recording"] == {
        "file": REC + "east.vynt", "format": "vynt", "loop": True, "stamps": "now",
        "state_file": STATE + "east.json",
        "found": {"bytes": 64, "magic": "VYNT", "library_check": False}, "sensor_contacted": False}
    assert d["sensor_ip"] is None and d["sensor_register_address"] == "192.168.1.128:1234"
    assert d["parameters"]["recording_file"] == REC + "east.vynt"
    assert v.describe(v.parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "127.0.0.2"}))["recording"] is None


def test_check_text(recordings):
    code, out, err = run(["check"], dict(BASE, SENSOR_ID="east"))
    assert code == 0 and err == ""
    assert 'recording_file: "/var/lib/metrolla/recordings/east.vynt"' in out
    assert out.endswith("# exec: /ros2_ws/install/voyant_ros/lib/voyant_ros/voyant_sensor_node "
                        "--ros-args -r __ns:=/east -r point_cloud:=point_cloud --params-file "
                        "/tmp/voyant/params.yaml\n")


def test_check_json(recordings):
    code, out, err = run(["check", "--json"], dict(BASE))
    doc = json.loads(out)
    assert code == 0 and doc["recording"]["file"] == REC + "east.vynt"
    assert doc["recording"]["found"]["magic"] == "VYNT"
    assert params_of(doc["params_yaml"])["recording_loop"] is True


def test_check_refuses_a_bad_file(recordings):
    (recordings / "east.vynt").write_bytes(b"\xd4\xc3\xb2\xa1" + bytes(20))
    code, out, err = run(["check", "--json"], dict(BASE))
    assert code == 1
    (problem,) = json.loads(out)["refused"]
    assert "is not a .vynt recording: the file is a pcap capture" in problem
    assert err.count("\n") == 1 and err.startswith("voyant-driver: refusing to start: RECORDING_FILE=")


# ---- run -----------------------------------------------------------------------------------------------

@pytest.fixture
def execve(monkeypatch):
    calls = []
    monkeypatch.setattr(v.os, "execve", lambda path, argv, env: calls.append((path, argv, env)))
    return calls


def test_run_starts_the_node_on_a_good_file(recordings, state_dir, execve, tmp_path):
    env = dict(BASE, SENSOR_ID="east", RECORDING_STATE_FILE=STATE + "east.json",
               VOYANT_RUN_DIR=str(tmp_path / "run"), ROS_HOME=str(tmp_path / "ros"))
    code, out, err = run([], env)
    assert code == 1  # only because the patched execve returned
    (path, argv, child_env), = execve
    assert path == v.DRIVER_NODE
    params = params_of((tmp_path / "run" / "params.yaml").read_text())
    assert params["recording_file"] == REC + "east.vynt"
    assert params["recording_state_file"] == STATE + "east.json"
    # The first state is written before the node starts, and the node is told its start time.
    state = json.loads((state_dir / "east.json").read_text())
    assert state == {"state": "playing", "loops_done": 0, "started_at": state["started_at"]}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", state["started_at"])
    assert child_env["METROLLA_RECORDING_STARTED_AT"] == state["started_at"]
    assert stat.S_IMODE((state_dir / "east.json").stat().st_mode) == 0o644
    assert sorted(p.name for p in state_dir.iterdir()) == ["east.json"]  # no temporary file left
    assert err.startswith("voyant-driver: Voyant Carbon (voyant-api 1.0.1, firmware FPGA v1.5.6 / "
                          "MCU v4.1.0) recording /var/lib/metrolla/recordings/east.vynt (vynt, loop, "
                          "stamps now), no sensor contacted, topic /east/point_cloud")


def test_run_without_a_state_file_writes_none(recordings, state_dir, execve, tmp_path):
    code, out, err = run([], dict(BASE, VOYANT_RUN_DIR=str(tmp_path / "run"),
                                  ROS_HOME=str(tmp_path / "ros")))
    assert len(execve) == 1 and "METROLLA_RECORDING_STARTED_AT" not in execve[0][2]
    assert list(state_dir.iterdir()) == []


def test_run_refuses_when_the_state_file_cannot_be_written(recordings, state_dir, execve, tmp_path):
    if os.getuid() == 0:
        pytest.skip("root writes anywhere")
    state_dir.chmod(0o555)
    try:
        code, out, err = run([], dict(BASE, RECORDING_STATE_FILE=STATE + "east.json",
                                      VOYANT_RUN_DIR=str(tmp_path / "run")))
    finally:
        state_dir.chmod(0o755)
    assert code == 1 and execve == []
    assert err.startswith(f"voyant-driver: refusing to start: RECORDING_STATE_FILE='{STATE}east.json' "
                          "cannot be written (Permission denied) as uid")
    assert "a writable directory mounted at /run/metrolla/recording-state/" in err
    assert not (tmp_path / "run").exists()


def test_run_refuses_when_the_state_directory_is_missing(recordings, execve, tmp_path, monkeypatch):
    monkeypatch.setattr(v, "STATE_FS_ROOT", str(tmp_path / "no-such-directory") + "/")
    code, out, err = run([], dict(BASE, RECORDING_STATE_FILE=STATE + "east.json"))
    assert code == 1 and execve == [] and "cannot be written (No such file or directory)" in err


@pytest.mark.parametrize("data", [b"", b"\xd4\xc3\xb2\xa1" + bytes(20), b"not a recording\n"])
def test_run_never_starts_the_node_on_a_file_it_cannot_read(recordings, state_dir, execve, tmp_path, data):
    (recordings / "east.vynt").write_bytes(data)
    code, out, err = run([], dict(BASE, RECORDING_STATE_FILE=STATE + "east.json",
                                  VOYANT_RUN_DIR=str(tmp_path / "run")))
    assert code == 1 and execve == []
    assert err.count("\n") == 1 and "refusing to start: RECORDING_FILE=" in err
    assert list(state_dir.iterdir()) == [] and not (tmp_path / "run").exists()


def test_run_never_starts_the_node_on_a_file_the_library_refuses(recordings, state_dir, execve,
                                                                  monkeypatch, tmp_path):
    monkeypatch.setattr(v, "run_probe", lambda path: {"ok": False, "error": "no frame"})
    code, out, err = run([], dict(BASE, VOYANT_RUN_DIR=str(tmp_path / "run")))
    assert code == 1 and execve == [] and "cannot be played: voyant-api says: no frame" in err


def test_run_missing_file(execve, tmp_path, monkeypatch):
    monkeypatch.setattr(v, "RECORDINGS_FS_ROOT", str(tmp_path) + "/")
    code, out, err = run([], dict(BASE))
    assert code == 1 and execve == [] and "does not exist" in err


# ---- the image ---------------------------------------------------------------------------------------

def test_image_label_names_the_formats_it_reads():
    dockerfile = (REPO / "Dockerfile").read_text()
    (label,) = re.findall(r'LABEL com\.metrolla\.driver\.recording="([^"]*)"', dockerfile)
    assert tuple(label.split(",")) == v.RECORDING_FORMATS == ("vynt",)


def test_selfcheck_needs_the_probe(monkeypatch, tmp_path):
    node = tmp_path / "node"
    node.write_text("#!/bin/sh\n")
    node.chmod(0o755)
    monkeypatch.setattr(v, "DRIVER_SOURCE", str(REPO / "src" / "sensor_driver.cpp"))
    monkeypatch.setattr(v, "DRIVER_NODE", str(node))
    monkeypatch.setattr(v, "PROBE_TOOL", str(tmp_path / "missing"))
    code, out, err = run(["selfcheck"], {})
    assert code == 1 and "/missing is missing or not executable" in err
    fake_tool(tmp_path, monkeypatch, "echo 'Segmentation fault' >&2\nexit 139\n")
    code, out, err = run(["selfcheck"], {})
    assert code == 1 and "did not answer for a missing file as expected" in err
    fake_tool(tmp_path, monkeypatch, "echo '{\"ok\": true}'\n")
    code, out, err = run(["selfcheck"], {})
    assert code == 1 and "did not answer for a missing file as expected" in err
    fake_tool(tmp_path, monkeypatch,
              "echo '{\"ok\": false, \"error\": \"Failed to open file: No such file\"}'\nexit 1\n")
    code, out, err = run(["selfcheck"], {})
    assert code == 0 and "selfcheck ok" in out and "voyant_recording_probe runs" in out


def test_the_probe_and_file_mode_are_built_into_the_image():
    cmake = (REPO / "CMakeLists.txt").read_text()
    assert "add_executable(voyant_sensor_node src/main.cpp src/sensor_driver.cpp " \
           "src/recording_playback.cpp)" in cmake
    assert "add_executable(voyant_recording_probe src/recording_probe.cpp)" in cmake
    install = cmake[cmake.index("install(TARGETS"):]
    assert "voyant_recording_probe" in install[:install.index(")")]


# ---- the recorded answers of the library -----------------------------------------------------------------

def test_recorded_probe_answers():
    """tests/regression/recording_probe.json: what voyant_recording_probe printed in the image
    for the smoke test's synthetic.vynt (docker/smoke/vynt_writer.cpp: 12 frames of 128 points,
    18 of them dropped returns, 10 Hz from 1700000000 s) and for tests/fixtures/recordings/
    broken.vynt. The smoke test compares them with the real tool's answers."""
    recorded = json.loads((REPO / "tests" / "regression" / "recording_probe.json").read_text())
    assert set(recorded) == {"synthetic.vynt", "broken.vynt"}
    good = recorded["synthetic.vynt"]["probe"]
    assert good == {"ok": True, "api_version": "1.0.1", "frames_read": 12, "end_of_file": True,
                    "points": 110, "device_id": "SIM-SW", "carries_state": True,
                    "first_stamp_ns": 1700000000000000000, "last_stamp_ns": 1700000001100000000,
                    "period_ns": 100000000}
    assert recorded["synthetic.vynt"]["bytes"] > 12 * 128 * 36  # 36 bytes a point, and the states
    bad = recorded["broken.vynt"]
    assert bad["bytes"] == (FIXTURES / "broken.vynt").stat().st_size == 64
    assert bad["probe"]["ok"] is False and bad["probe"]["error"]
    assert (FIXTURES / "broken.vynt").read_bytes()[:4] == v.VYNT_MAGIC
