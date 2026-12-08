#!/usr/bin/env python3
"""Environment contract of the Metrolla Voyant driver image (docs/METROLLA_DRIVER_CONTRACT.md).

Reads the container's environment, refuses to start on any value it does not understand, writes
the node's ROS parameters file and (subcommand ``run``) execs ``voyant_sensor_node`` with it, so
signals reach the driver itself. With RECORDING_FILE the node plays a .vynt recording instead of a
sensor ("Recording playback" in the contract document): the file is checked here first, and no
sensor is contacted.

Standard library only: it runs in the image before the driver and in the unit and regression tests
outside the image, where there is no ROS.

Subcommands:
  run              validate, write the parameters file, exec the driver (the image's default)
  check [--json]   validate and print what ``run`` would write and exec; nothing is started
  selfcheck        check the contract against the driver source and binary in this image (run at
                   image build)

Exit codes: 0 ok; 1 refused (a value this image does not understand, nowhere to write, or an
unknown command).
"""

from __future__ import annotations

import difflib
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping

PROG = "voyant-driver"
EXIT_OK = 0
EXIT_REFUSED = 1

WORKSPACE = "/ros2_ws"
DRIVER_NODE = WORKSPACE + "/install/voyant_ros/lib/voyant_ros/voyant_sensor_node"
# The driver source in the image (COPY . ./voyant-ros); selfcheck reads its declared parameters.
DRIVER_SOURCE = WORKSPACE + "/src/voyant-ros/src/sensor_driver.cpp"
# The start-up check of a recording by the library that plays it (src/recording_probe.cpp).
PROBE_TOOL = WORKSPACE + "/install/voyant_ros/lib/voyant_ros/voyant_recording_probe"
DEFAULT_RUN_DIR = "/tmp/voyant"
DEFAULT_ROS_HOME = "/tmp/ros"

# Recording playback (RECORDING_FILE). The product mounts recordings read-only at this directory.
RECORDINGS_DIR = "/var/lib/metrolla/recordings/"
# Where RECORDINGS_DIR is on this machine's file system: the same path in the image; the tests point
# it at a fixture directory.
RECORDINGS_FS_ROOT = RECORDINGS_DIR
RECORDING_FORMATS = ("vynt",)  # Voyant's own recording format, read by voyant-api's VoyantPlayback
MAX_RECORDING_PATH = 255
# A .vynt file starts with these four bytes (seen in Voyant's published v1.0.0 recordings and in
# every file voyant-api 1.0.1's recorder writes; the format itself is not documented).
VYNT_MAGIC = b"VYNT"
# Other files a user may point RECORDING_FILE at, by their first four bytes.
OTHER_MAGICS = {
    b"\xd4\xc3\xb2\xa1": "a pcap capture", b"\xa1\xb2\xc3\xd4": "a pcap capture",
    b"\x4d\x3c\xb2\xa1": "a pcap capture", b"\xa1\xb2\x3c\x4d": "a pcap capture",
    b"\x0a\x0d\x0d\x0a": "a pcapng capture",
    b"\x89MCA": "an MCAP bag",
}
PROBE_FRAMES = 20  # frames the start-up check reads through the library
PROBE_TIMEOUT_S = 60
# Capture formats this image cannot play, refused by name with why (docs/METROLLA_DRIVER_CONTRACT.md,
# "Recording playback": a capture of the Carbon's UDP stream).
_NO_PCAP = ("the driver has no reader for a capture of the Carbon's UDP stream (voyant-api's client "
            "takes its data from its own socket only); record with Voyant's recorder instead, "
            "which writes .vynt")
NOT_READ_FORMATS = {"pcap": _NO_PCAP, "pcapng": _NO_PCAP}
# RECORDING_STATE_FILE: where the playback state is written. The product mounts a writable directory
# here (the root file system is read-only); the tests point STATE_FS_ROOT at a temporary one.
STATE_DIR = "/run/metrolla/recording-state/"
STATE_FS_ROOT = STATE_DIR
# The node is told the start time of the play through its environment (the first state file is
# written here, before the node starts, and the node keeps that start time).
STARTED_AT_ENV = "METROLLA_RECORDING_STARTED_AT"

DEFAULT_DATA_PORT = 5678  # the Carbon client's port (vendor config/sensor_params.yaml, v1.0.1)
MULTICAST_GROUP = "239.255.48.84"  # the Carbon client's multicast group (vendor config, v1.0.1)
# The sensor's register port: the primary client writes the push destination, the SDL settings
# and the clock discipline there (voyant-api 1.0.1's default fpga_target_addr is
# 192.168.1.128:1234; the port is the sensor's, not a setting).
SENSOR_REGISTER_PORT = 1234
MIN_PORT = 1024  # the driver runs as a non-root uid with no capability: no port below 1024
MAX_PORT = 65535
DEFAULT_FRAME_ID = "voyant_sensor"  # the vendor config's frame_id (what the legacy image uses)
NODE_TOPIC = "point_cloud"  # the node's publisher name (src/sensor_driver.cpp), relative
DEFAULT_TOPIC = NODE_TOPIC  # /point_cloud, or /<SENSOR_ID>/point_cloud

# With a recording and no HOST_IP / SENSOR_IP the node's sensor parameters are not read; these
# are rendered: voyant-api's "let the system choose" interface and its default register address.
UNSET_INTERFACE = "0.0.0.0"
DEFAULT_SENSOR_REGISTER_ADDRESS = "192.168.1.128:1234"

TRUE_WORDS = ("1", "true", "yes", "on")
FALSE_WORDS = ("0", "false", "no", "off")


# --------------------------------------------------------------------------------------------
# Models. The image is the vendor's voyant-ros v1.0.1 built with voyant-api 1.0.1 (Dockerfile
# VOYANT_API_VERSION), whose CarbonClient drives a Voyant Carbon with firmware FPGA v1.5.6 /
# MCU v4.1.0 (older firmware is not compatible). The Carbon is Metrolla's target (owner,
# 22 Nov 2026); the Carbon Dev Kit (Meadowlark) is not: voyant-api 1.0 no longer receives it.
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Model:
    key: str
    label: str
    names: tuple[str, ...]  # accepted spellings after normalising


MODELS_LIST = (
    Model("carbon", "Voyant Carbon (voyant-api 1.0.1, firmware FPGA v1.5.6 / MCU v4.1.0)",
          ("carbon",)),
)
MODELS = {name: m for m in MODELS_LIST for name in m.names}
# Names that are Voyant products this image cannot receive, with why.
_DEV_KIT = ("the Carbon Dev Kit (Meadowlark) is not a target: voyant-api 1.0.1, which this image "
            "is built with for the Voyant Carbon, no longer receives it (docs/VENDOR_DIFF.md)")
NOT_THIS_IMAGE = {name: _DEV_KIT for name in ("meadowlark", "mdl", "carbon-dev-kit",
                                              "carbon-devkit", "dev-kit", "devkit")}


def normalise_model(value: str) -> str:
    """LIDAR_MODEL to a lookup key: any case, '_', '-' or ' ', optional 'voyant-' prefix."""
    key = re.sub(r"[_ ]", "-", value.strip().lower())
    if key.startswith("voyant-"):
        key = key[len("voyant-"):]
    return key


def model_list() -> str:
    return ", ".join(name for m in MODELS_LIST for name in m.names)


# --------------------------------------------------------------------------------------------
# Environment variables.
# --------------------------------------------------------------------------------------------

REQUIRED = ("LIDAR_MODEL", "SENSOR_IP")
OPTIONAL = ("SENSOR_ID", "DATA_PORT", "DEVICE_PORT", "HOST_IP", "FRAME_ID", "POINTCLOUD_TOPIC",
            "TIME_MODE", "PUBLISH_SCAN", "VOYANT_RUN_DIR", "RECORDING_FILE", "RECORDING_FORMAT",
            "RECORDING_LOOP", "RECORDING_STAMPS", "RECORDING_METADATA", "RECORDING_STATE_FILE")
COMPAT = ("DUAL_LIDAR",)  # read only to refuse a dual-lidar request; one container per sensor
KNOWN = REQUIRED + OPTIONAL + COMPAT
# Names the vendor's parameters, the repo's compose file or other drivers use for the same thing.
ALIASES = {
    "LIDAR_TYPE": "LIDAR_MODEL", "SENSOR_TYPE": "LIDAR_MODEL", "SENSOR_MODEL": "LIDAR_MODEL",
    "LIDAR_IP": "SENSOR_IP", "DEVICE_IP": "SENSOR_IP",
    "SENSOR_PORT": "DATA_PORT", "LIDAR_PORT": "DATA_PORT", "BINDING_ADDRESS": "DATA_PORT",
    "INTERFACE_ADDRESS": "HOST_IP", "HOST_ADDRESS": "HOST_IP", "LIDAR_INTERFACE_DEV": "HOST_IP",
    "ROS_FRAME_ID": "FRAME_ID", "TOPIC_NAME": "POINTCLOUD_TOPIC", "TIMESTAMP_MODE": "TIME_MODE",
    "USE_LIDAR_CLOCK": "TIME_MODE",
    "RECORDING_PATH": "RECORDING_FILE", "RECORDING_TIMESTAMPS": "RECORDING_STAMPS",
    "RECORDING_TIME": "RECORDING_STAMPS", "RECORDING_REPEAT": "RECORDING_LOOP",
    "RECORDING_STATE": "RECORDING_STATE_FILE",
}
# Variables of the released image that mean nothing in contract mode, with why.
NOT_IN_CONTRACT = {
    "VIZ_BRIDGE": "contract mode starts the driver only, without a Foxglove bridge; unset it",
}
# Any other variable that starts with one of these is refused as a probable typo. METROLLA_ is not
# among them: the stack may pass its own METROLLA_* variables to every service.
STRICT_PREFIXES = ("VOYANT_", "LIDAR_", "SENSOR_", "DATA_", "DEVICE_", "HOST_", "TIME_", "FRAME_",
                   "POINTCLOUD_", "PUBLISH_", "BINDING_", "INTERFACE_", "MULTICAST_", "TOPIC_",
                   "TIMESTAMP_", "USE_LIDAR", "ROS_FRAME", "DUAL_", "RECORDING_")

ACCEPTED = {
    "LIDAR_MODEL": f"a Voyant model this image receives: {model_list()}",
    "SENSOR_IP": "the sensor's own IPv4 address, for example 192.168.1.128",
    "SENSOR_ID": "a lowercase letter then up to 30 lowercase letters, digits or single '_'",
    "DATA_PORT": f"a UDP port {MIN_PORT}-{MAX_PORT} (default {DEFAULT_DATA_PORT})",
    "DEVICE_PORT": "unset: the client talks to the sensor's register port "
                   f"{SENSOR_REGISTER_PORT}, which is the sensor's, not a setting",
    "HOST_IP": "the host's IPv4 address on the sensor network, optionally with /1-/32",
    "FRAME_ID": f"letters, digits and '_', not starting with a digit (default {DEFAULT_FRAME_ID})",
    "POINTCLOUD_TOPIC": f"a ROS topic name (default {DEFAULT_TOPIC})",
    "TIME_MODE": "sensor (the default: the sensor's frame time, its clock disciplined to the "
                 "host's) or host (the host's clock when the node publishes)",
    "PUBLISH_SCAN": "a false value (0, false, no, off): this driver has no laser scan output",
    "VOYANT_RUN_DIR": f"an absolute directory path (default {DEFAULT_RUN_DIR})",
    "RECORDING_FILE": f"the absolute path of a .vynt recording under {RECORDINGS_DIR}",
    "RECORDING_FORMAT": "vynt (with RECORDING_FILE)",
    "RECORDING_LOOP": "1 (loop, the default) or 0 (play once), with RECORDING_FILE",
    "RECORDING_STAMPS": "now (host time with the recorded spacing, the default) or recorded, with "
                        "RECORDING_FILE",
    "RECORDING_METADATA": "unset: a .vynt recording needs no side file",
    "RECORDING_STATE_FILE": f"the absolute path of a .json file directly under {STATE_DIR}, with "
                            "RECORDING_FILE",
}

_PORT_RE = re.compile(r"[1-9][0-9]{0,4}")
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
_IPV4_RE = re.compile(rf"{_OCTET}\.{_OCTET}\.{_OCTET}\.{_OCTET}")
_PREFIX_RE = re.compile(r"[1-9]|[12][0-9]|3[0-2]")
_SENSOR_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,30}")  # metrolla-edge deployment schema, sensors[].id
_FRAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_TOPIC_RE = re.compile(r"/?[A-Za-z][A-Za-z0-9_]*(?:/[A-Za-z][A-Za-z0-9_]*)*")
_RECORDING_RE = re.compile(re.escape(RECORDINGS_DIR) + r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
_STATE_RE = re.compile(re.escape(STATE_DIR) + r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,122}\.json")


def route_source(sensor_ip: str, port: int) -> str:
    """The host's own address on the route to the sensor (a UDP connect sends nothing)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((sensor_ip, port))
        return sock.getsockname()[0]


@dataclass
class Recording:
    """RECORDING_FILE and its companions: the node plays this .vynt file instead of a sensor."""
    file: str
    format: str
    loop: bool
    stamps: str = "now"  # now: host clock, recorded spacing; recorded: the frames' own time
    state_file: str | None = None  # RECORDING_STATE_FILE: where the playback state is written
    facts: dict = field(default_factory=dict)  # what inspect_recording found


@dataclass
class Settings:
    model: Model
    sensor_ip: str | None  # None only with a recording: no sensor is contacted
    sensor_id: str | None
    data_port: int
    host_ip: str | None  # as given (may carry a prefix)
    interface_address: str  # the address the driver joins the multicast group on
    interface_from: str  # "HOST_IP" or "route to SENSOR_IP"
    frame_id: str
    topic: str
    time_mode: str
    run_dir: str
    sources: dict[str, str] = field(default_factory=dict)  # variable -> "env" or "default"
    recording: Recording | None = None

    @property
    def namespace(self) -> str:
        return "/" + self.sensor_id if self.sensor_id else "/"

    @property
    def resolved_topic(self) -> str:
        if self.topic.startswith("/"):
            return self.topic
        return self.namespace.rstrip("/") + "/" + self.topic

    @property
    def params_path(self) -> str:
        return self.run_dir.rstrip("/") + "/params.yaml"


class Refused(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


def shown(value: str) -> str:
    """A value as it appears in a message: quoted, escaped, cut short."""
    text = value if len(value) <= 64 else value[:61] + "..."
    if text.isprintable() and text.isascii():
        return "'" + text + "'"
    return ascii(text)


def _recording_path(name: str, value: str, problems: list[str], example: str) -> bool:
    """The path rules of RECORDING_FILE (the file itself is checked later)."""
    if not _RECORDING_RE.fullmatch(value) or any(part in (".", "..") for part in value.split("/")):
        problems.append(f"{name}={shown(value)} is not a file path this image reads; accepted: a path "
                        f"under {RECORDINGS_DIR} of letters, digits, '_', '.', '-' and '/', without "
                        f"'.' or '..' components, for example {RECORDINGS_DIR}{example}")
        return False
    if len(value) > MAX_RECORDING_PATH:
        problems.append(f"{name} is {len(value)} characters long; accepted: a path of at most "
                        f"{MAX_RECORDING_PATH} characters")
        return False
    return True


def _ipv4(name: str, value: str, problems: list[str], what: str) -> ipaddress.IPv4Address | None:
    if not _IPV4_RE.fullmatch(value):
        problems.append(f"{name}={shown(value)} is not an IPv4 address; accepted: {what} in dotted "
                        "decimal without leading zeros, for example 192.168.1.20")
        return None
    address = ipaddress.IPv4Address(value)
    if address.is_unspecified or address.is_multicast or address.is_reserved or \
            address == ipaddress.IPv4Address("255.255.255.255"):
        problems.append(f"{name}={shown(value)} is not a unicast address; accepted: {what}, not "
                        "0.0.0.0, multicast (224-239.x.x.x), 240.x.x.x and above or broadcast")
        return None
    return address


def _false_only(name: str, value: str, problems: list[str], why: str) -> None:
    word = value.lower()
    if word in FALSE_WORDS:
        return
    if word in TRUE_WORDS:
        problems.append(f"{name}={shown(value)} is not supported by this image; accepted: unset or "
                        f"a false value ({', '.join(FALSE_WORDS)}). {why}")
        return
    problems.append(f"{name}={shown(value)} is not a boolean; accepted: unset or a false value "
                    f"({', '.join(FALSE_WORDS)}, any case). {why}")


def parse(env: Mapping[str, str],
          route: Callable[[str, int], str] = route_source) -> Settings:
    """Validate the environment. Raises Refused with one line per problem. ``route`` finds the
    host's address towards the sensor when HOST_IP is not set (only when everything else is
    valid)."""
    problems: list[str] = []
    sources: dict[str, str] = {}

    def get(name: str) -> str | None:
        value = env.get(name)
        if value is None:
            sources[name] = "default"
            return None
        sources[name] = "env"
        return value

    # The switch itself (voyant_entrypoint.sh hands over for any value but unset, empty and 0).
    switch = env.get("METROLLA_DRIVER_CONTRACT")
    if switch is not None and switch != "1":
        problems.append(f"METROLLA_DRIVER_CONTRACT={shown(switch)} is not a contract version this "
                        "image knows; accepted: 1 (this contract), or unset, empty or 0 for the "
                        "image's released behaviour")

    # Empty values: a template that rendered nothing must not fall back to a default silently.
    for name in REQUIRED + OPTIONAL:  # an empty DUAL_LIDAR means false, as in the Seyond image
        if name in env and env[name] == "" and name not in ("DEVICE_PORT", "RECORDING_METADATA"):
            problems.append(f"{name} is set but empty; accepted: {ACCEPTED[name]}"
                            + ("" if name in REQUIRED else ", or unset it for the default"))
    present = {k: v for k, v in env.items() if k in KNOWN and v != ""}

    # LIDAR_MODEL
    model = None
    raw = present.get("LIDAR_MODEL")
    if "LIDAR_MODEL" not in env:
        problems.append("LIDAR_MODEL is not set; accepted (any case, '_' or '-', optional "
                        f"'voyant-' prefix): {model_list()}")
    elif raw is not None:
        key = normalise_model(raw)
        if key in MODELS:
            model = MODELS[key]
        elif key in NOT_THIS_IMAGE:
            problems.append(f"LIDAR_MODEL={shown(raw)} is not supported by this image: "
                            f"{NOT_THIS_IMAGE[key]}; accepted: {model_list()}")
        else:
            problems.append(f"LIDAR_MODEL={shown(raw)} is not a Voyant model this image knows; "
                            "accepted (any case, '_' or '-', optional 'voyant-' prefix): "
                            f"{model_list()}")
    get("LIDAR_MODEL")

    # SENSOR_IP. With RECORDING_FILE the node plays a file and contacts no sensor: optional.
    recording_mode = "RECORDING_FILE" in env
    sensor = None
    if "SENSOR_IP" not in env and not recording_mode:
        problems.append("SENSOR_IP is not set; accepted: the sensor's own IPv4 address, for example "
                        "192.168.1.128")
    elif "SENSOR_IP" in present:
        sensor = _ipv4("SENSOR_IP", present["SENSOR_IP"], problems, "the sensor's own IPv4 address")
    get("SENSOR_IP")

    # SENSOR_ID
    sensor_id = None
    value = get("SENSOR_ID")
    if value:
        if not _SENSOR_ID_RE.fullmatch(value) or "__" in value:
            problems.append(f"SENSOR_ID={shown(value)} is not a sensor id; accepted: 1-31 characters, "
                            "a lowercase letter then lowercase letters, digits or single '_' (it "
                            "becomes the node's ROS namespace)")
        else:
            sensor_id = value

    # DATA_PORT: the port the Carbon client binds (binding_address); the sensor streams to it.
    data_port = DEFAULT_DATA_PORT
    value = get("DATA_PORT")
    if value:
        if not _PORT_RE.fullmatch(value) or not MIN_PORT <= int(value) <= MAX_PORT:
            problems.append(f"DATA_PORT={shown(value)} is not a usable UDP port; accepted: a whole "
                            f"number {MIN_PORT}-{MAX_PORT} without leading zeros (default "
                            f"{DEFAULT_DATA_PORT}, the port the Carbon client binds)")
        else:
            data_port = int(value)

    # DEVICE_PORT: the client talks to the sensor's register port, which is the sensor's.
    value = get("DEVICE_PORT")
    if value is not None:
        problems.append(f"DEVICE_PORT={shown(value)} is not supported by this image; accepted: "
                        "unset. The Carbon client talks to the sensor's register port "
                        f"{SENSOR_REGISTER_PORT} (the sensor's, not a setting); only DATA_PORT "
                        "(the port it receives on) is a setting")

    # HOST_IP: the host's address on the sensor network (interface_address).
    host_ip = None
    host = None
    value = get("HOST_IP")
    if value:
        address, _, prefix = value.partition("/")
        if "/" in value and not _PREFIX_RE.fullmatch(prefix):
            problems.append(f"HOST_IP={shown(value)} has no usable prefix length; accepted: the "
                            "host's IPv4 address on the sensor network, optionally with /1-/32, for "
                            "example 192.168.1.100/24")
        else:
            host = _ipv4("HOST_IP", address, problems,
                         "the host's IPv4 address on the sensor network (optionally with /1-/32)")
            if host is not None:
                host_ip = value
                if sensor is not None and host == sensor:
                    problems.append(f"HOST_IP={shown(value)} is the sensor's own address; accepted: "
                                    "the host's address on the sensor network")
                    host_ip = None
                elif sensor is not None and prefix:
                    network = ipaddress.IPv4Interface(value).network
                    if sensor not in network:
                        problems.append(f"HOST_IP={shown(value)}: the sensor at {sensor} is not in "
                                        f"the host's subnet {network}; accepted: a host address in "
                                        "the sensor's subnet")
                        host_ip = None

    # FRAME_ID
    frame_id = DEFAULT_FRAME_ID
    value = get("FRAME_ID")
    if value:
        if not _FRAME_RE.fullmatch(value):
            problems.append(f"FRAME_ID={shown(value)} is not a frame id; accepted: 1-64 characters, "
                            "letters, digits and '_', not starting with a digit (default "
                            f"{DEFAULT_FRAME_ID})")
        else:
            frame_id = value

    # POINTCLOUD_TOPIC
    topic = DEFAULT_TOPIC
    value = get("POINTCLOUD_TOPIC")
    if value:
        if not _TOPIC_RE.fullmatch(value) or "__" in value or len(value) > 200:
            problems.append(f"POINTCLOUD_TOPIC={shown(value)} is not a ROS topic name; accepted: "
                            "'/'-separated tokens of letters, digits and single '_', each starting "
                            "with a letter, absolute (/x) or relative to the SENSOR_ID namespace "
                            f"(default {DEFAULT_TOPIC})")
        else:
            topic = value

    # TIME_MODE. voyant-api 1.0 stamps each frame with the sensor FPGA's time, and the (primary)
    # client disciplines that clock to the host's continuously (vendor: sub-100 us), so "sensor"
    # is host-synchronised time from the sensor; "host" is the ROS clock when the node converts
    # the frame (timestamp_mode 1, TIME_FROM_ROS).
    time_mode = "sensor"
    value = get("TIME_MODE")
    if value:
        word = value.lower()
        if word in ("sensor", "host"):
            time_mode = word
        elif word in ("gps", "ptp", "ntp"):
            problems.append(f"TIME_MODE={shown(value)} is not supported by this image; accepted: "
                            "sensor (the default) or host. The Carbon client disciplines the "
                            "sensor's clock to the host's; keep the host's clock synchronised "
                            "(PTP or NTP on the host) instead")
        else:
            problems.append(f"TIME_MODE={shown(value)} is not a time mode; accepted, any case: "
                            "sensor (the sensor's frame time, its clock disciplined to the host's; "
                            "the default) or host (the host's clock when the node publishes)")

    # PUBLISH_SCAN: the driver has no LaserScan output.
    value = get("PUBLISH_SCAN")
    if value:
        _false_only("PUBLISH_SCAN", value, problems,
                    "voyant_ros publishes point clouds only, no laser scan")

    # VOYANT_RUN_DIR
    run_dir = DEFAULT_RUN_DIR
    value = get("VOYANT_RUN_DIR")
    if value:
        if not value.startswith("/") or not re.fullmatch(r"/[A-Za-z0-9_./-]*", value) or \
                "/../" in value + "/":
            problems.append(f"VOYANT_RUN_DIR={shown(value)} is not an absolute directory path; "
                            "accepted: an absolute path of letters, digits, '_', '.', '-' and '/' "
                            f"(default {DEFAULT_RUN_DIR})")
        else:
            run_dir = value

    # DUAL_LIDAR (the Seyond image's flag)
    value = env.get("DUAL_LIDAR")
    if value:
        _false_only("DUAL_LIDAR", value, problems, "Run one container per Voyant sensor")

    # RECORDING_FILE, RECORDING_FORMAT, RECORDING_LOOP, RECORDING_STAMPS, RECORDING_STATE_FILE:
    # recording playback. Only the names and paths are checked here; the file is inspected before
    # the driver starts (inspect).
    recording = None
    rec_file = get("RECORDING_FILE")
    rec_format = get("RECORDING_FORMAT")
    rec_loop = get("RECORDING_LOOP")
    rec_stamps = get("RECORDING_STAMPS")
    rec_meta = get("RECORDING_METADATA")
    rec_state = get("RECORDING_STATE_FILE")
    path_ok = bool(rec_file) and _recording_path("RECORDING_FILE", rec_file, problems, "east.vynt")
    fmt = None
    if rec_format and not recording_mode:
        problems.append(f"RECORDING_FORMAT={shown(rec_format)} is set without RECORDING_FILE; "
                        "accepted: unset, or together with RECORDING_FILE")
    elif rec_format:
        word = rec_format.lower()
        if word in NOT_READ_FORMATS:
            problems.append(f"RECORDING_FORMAT={shown(rec_format)} is not supported by this image: "
                            f"{NOT_READ_FORMATS[word]}; accepted: {', '.join(RECORDING_FORMATS)}")
        elif word not in RECORDING_FORMATS:
            problems.append(f"RECORDING_FORMAT={shown(rec_format)} is not a recording format this "
                            f"image reads; accepted: {', '.join(RECORDING_FORMATS)} (Voyant's own "
                            "recording format, written by voyant-api 1.0 or later)")
        else:
            fmt = word
    elif rec_file:
        problems.append("RECORDING_FORMAT is not set; accepted with RECORDING_FILE: "
                        f"{', '.join(RECORDING_FORMATS)}")
    loop = True
    if rec_loop and not recording_mode:
        problems.append(f"RECORDING_LOOP={shown(rec_loop)} is set without RECORDING_FILE; accepted: "
                        "unset, or together with RECORDING_FILE")
    elif rec_loop:
        if rec_loop not in ("0", "1"):
            problems.append(f"RECORDING_LOOP={shown(rec_loop)} is not 1 or 0; accepted: 1 (play the "
                            "file in a loop, the default) or 0 (play it once; the driver then stays "
                            "up and publishes nothing)")
        else:
            loop = rec_loop == "1"
    stamps = "now"
    if rec_stamps and not recording_mode:
        problems.append(f"RECORDING_STAMPS={shown(rec_stamps)} is set without RECORDING_FILE; "
                        "accepted: unset, or together with RECORDING_FILE")
    elif rec_stamps:
        if rec_stamps.lower() not in ("now", "recorded"):
            problems.append(f"RECORDING_STAMPS={shown(rec_stamps)} is not now or recorded; accepted: "
                            "now (clouds stamped with this host's clock, keeping the recorded "
                            "spacing; the default) or recorded (the frames' own recorded time)")
        else:
            stamps = rec_stamps.lower()
    if rec_meta is not None:
        problems.append(f"RECORDING_METADATA={shown(rec_meta)} is not supported by this image; "
                        "accepted: unset. A .vynt recording holds the decoded points and the "
                        "sensor's state, so the driver needs no side file")
    if rec_state and not recording_mode:
        problems.append(f"RECORDING_STATE_FILE={shown(rec_state)} is set without RECORDING_FILE; "
                        "accepted: unset, or together with RECORDING_FILE")
    elif rec_state and not _STATE_RE.fullmatch(rec_state):
        problems.append(f"RECORDING_STATE_FILE={shown(rec_state)} is not a state file path this image "
                        f"writes; accepted: {STATE_DIR}<name>.json, the name of letters, digits, '_', "
                        f"'.' and '-' (no directories), for example {STATE_DIR}east.json")
        rec_state = None
    if path_ok and fmt:
        recording = Recording(file=rec_file, format=fmt, loop=loop, stamps=stamps,
                              state_file=rec_state or None)

    # Unknown variables under this image's prefixes.
    for name in sorted(env):
        if name in KNOWN or not (name.startswith(STRICT_PREFIXES) or name in NOT_IN_CONTRACT):
            continue
        if name in NOT_IN_CONTRACT:
            hint = f" ({NOT_IN_CONTRACT[name]})"
        else:
            close = [ALIASES[name]] if name in ALIASES else \
                difflib.get_close_matches(name, KNOWN, n=1, cutoff=0.6)
            hint = f" (did you mean {close[0]}?)" if close else ""
        problems.append(f"{name} is not a variable this image knows{hint}; accepted: "
                        f"{', '.join(KNOWN)}")

    # Where to join the stream: HOST_IP, or the host's address on the route to the sensor. A
    # recording contacts no sensor, so no route is looked up for it.
    interface_address, interface_from = "", ""
    if not problems:
        assert sensor is not None or recording is not None
        if host is not None:
            interface_address, interface_from = str(host), "HOST_IP"
        elif recording is not None:
            interface_address, interface_from = UNSET_INTERFACE, \
                "HOST_IP unset: no route is looked up for a recording; not read"
        else:
            try:
                interface_address = route(str(sensor), data_port)
                interface_from = "route to SENSOR_IP"
            except OSError as exc:
                problems.append(f"HOST_IP is not set and this host has no route to SENSOR_IP="
                                f"{sensor} ({exc.strerror or exc}); accepted: set HOST_IP to the "
                                "host's address on the sensor network, for example "
                                "192.168.1.100/24")

    if problems:
        raise Refused(problems)
    assert model is not None and (sensor is not None or recording is not None)
    return Settings(model=model, sensor_ip=str(sensor) if sensor is not None else None,
                    sensor_id=sensor_id, data_port=data_port,
                    host_ip=host_ip, interface_address=interface_address,
                    interface_from=interface_from, frame_id=frame_id, topic=topic,
                    time_mode=time_mode, run_dir=run_dir, sources=sources, recording=recording)


# --------------------------------------------------------------------------------------------
# The recording, checked before the driver starts. voyant-api does not document the .vynt format,
# so only the first four bytes are read here; the rest of the check is the library's own, through
# voyant_recording_probe (src/recording_probe.cpp): it opens the file as the node will and reads
# the first frames. Whatever the library does not open is refused with the library's own message
# (a recording made before voyant-api 1.0 is rejected there with the conversion command).
# --------------------------------------------------------------------------------------------


def _fs_path(path: str) -> str:
    return RECORDINGS_FS_ROOT.rstrip("/") + "/" + path[len(RECORDINGS_DIR):]


def _open_checked(name: str, path: str, what: str):
    """(problem or None, open binary handle, os.stat_result) for a file under RECORDINGS_DIR: it
    exists, is no link out of the directory, is a regular file and can be read."""
    fs_path = _fs_path(path)
    root = os.path.realpath(RECORDINGS_FS_ROOT)
    real = os.path.realpath(fs_path)
    if not os.path.lexists(fs_path):
        return (f"{name} does not exist; accepted: {what} mounted at {RECORDINGS_DIR} (for "
                "example a read-only bind mount of the host's recordings directory)"), None, None
    if not real.startswith(root.rstrip("/") + "/"):
        return f"{name} is a link out of {RECORDINGS_DIR}; accepted: a file inside it", None, None
    try:
        info = os.stat(real)
    except OSError as exc:
        return (f"{name} cannot be read ({exc.strerror}) as uid {os.getuid()}; accepted: a regular "
                "file readable by the driver's user"), None, None
    if not stat.S_ISREG(info.st_mode):
        return f"{name} is not a regular file; accepted: {what}", None, None
    try:
        handle = open(real, "rb")
    except OSError as exc:
        return (f"{name} cannot be read ({exc.strerror}) as uid {os.getuid()}; accepted: a regular "
                "file readable by the driver's user (for example mode 0644)"), None, None
    return None, handle, info


def run_probe(fs_path: str) -> dict | None:
    """What voyant_recording_probe says about the file: its JSON object ({"ok": true, ...} or
    {"ok": false, "error": ...}). None where the tool is not installed (outside the image: the
    unit and regression tiers), so only the image runs the library's check."""
    if not os.access(PROBE_TOOL, os.X_OK):
        return None
    try:
        done = subprocess.run([PROBE_TOOL, fs_path, str(PROBE_FRAMES)], capture_output=True,
                              text=True, timeout=PROBE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"voyant-api did not read its first frames in "
                                      f"{PROBE_TIMEOUT_S} s"}
    except OSError as exc:
        return {"ok": False, "error": f"voyant_recording_probe did not start ({exc.strerror})"}
    for line in reversed(done.stdout.splitlines()):
        if line.startswith("{"):
            try:
                found = json.loads(line)
            except ValueError:
                break
            if isinstance(found, dict) and isinstance(found.get("ok"), bool):
                return found
            break
    tail = (done.stderr.strip().splitlines() or ["no output"])[-1]
    return {"ok": False, "error": f"voyant_recording_probe exited {done.returncode}: {tail}"}


_MIGRATE = ("a recording made before voyant-api 1.0 (.bin) must be converted once with Voyant's "
            "voyant_recording_migrate --input FILE, which is in this image")


def inspect_recording(path: str, probe: Callable[[str], dict | None] | None = None
                      ) -> tuple[list[str], dict]:
    """Problems with the recording at path (one line each, naming RECORDING_FILE), and what the
    check found. ``probe`` is the library's check (run_probe unless a test gives its own)."""
    probe = probe or run_probe
    name = f"RECORDING_FILE={shown(path)}"
    what = "a .vynt recording written by voyant-api 1.0 or later"
    problem, handle, info = _open_checked(name, path, what)
    if problem:
        return [problem], {}
    with handle:
        head = handle.read(len(VYNT_MAGIC))
    if head != VYNT_MAGIC:
        if len(head) < len(VYNT_MAGIC):
            found = f"the file is {info.st_size} bytes long"
        elif head in OTHER_MAGICS:
            found = f"the file is {OTHER_MAGICS[head]}"
        else:
            found = f"the file starts with {head.hex()}"
        return [f"{name} is not a .vynt recording: {found}, a .vynt file starts with "
                f"{VYNT_MAGIC.hex()} ('{VYNT_MAGIC.decode()}'); accepted: {what} ({_MIGRATE})"], {}
    facts: dict = {"bytes": info.st_size, "magic": VYNT_MAGIC.decode(), "library_check": False}
    found = probe(_fs_path(path))
    if found is None:
        return [], facts
    if not found.get("ok"):
        return [f"{name} cannot be played: voyant-api says: {found.get('error') or 'no reason'}; "
                f"accepted: {what}, holding point-cloud frames ({_MIGRATE})"], {}
    period_ns = int(found.get("period_ns") or 0)
    facts.update({
        "library_check": True,
        "written_by_api": str(found.get("api_version", "")),
        "frames_read": int(found.get("frames_read", 0)),
        "whole_file_read": bool(found.get("end_of_file")),
        "points_in_first_frame": int(found.get("points", 0)),
        "device_id": str(found.get("device_id", "")),
        "carries_sensor_state": bool(found.get("carries_state")),
        "first_frame_time": _stamp_text(int(found.get("first_stamp_ns", 0))),
        "frame_period_s": round(period_ns / 1e9, 6),
    })
    return [], facts


def _stamp_text(stamp_ns: int) -> str:
    """Nanoseconds since the epoch as sec.nanosec, exactly (a float would round it)."""
    return f"{stamp_ns // 1_000_000_000}.{stamp_ns % 1_000_000_000:09d}"


def inspect(s: Settings, probe: Callable[[str], dict | None] | None = None) -> list[str]:
    """The recording, before the driver starts (run and check). Fills s.recording.facts."""
    if s.recording is None:
        return []
    problems, s.recording.facts = inspect_recording(s.recording.file, probe)
    return problems


# --------------------------------------------------------------------------------------------
# Rendering: the node's parameters (src/sensor_driver.cpp, getParams) as a ROS parameters file.
# --------------------------------------------------------------------------------------------


def parameters(s: Settings) -> list[tuple[str, str, object, str]]:
    """(name, type, value, why) for every parameter the node declares for a sensor, in
    declaration order. With a recording these are rendered exactly as for the live sensor (a
    recording replays as live) and the node does not read the client's ones."""
    if s.sensor_ip is not None:
        register = (f"{s.sensor_ip}:{SENSOR_REGISTER_PORT}",
                    "SENSOR_IP: the sensor's register port (push destination, clock, SDL)")
    else:
        register = (DEFAULT_SENSOR_REGISTER_ADDRESS,
                    "SENSOR_IP unset: voyant-api's default, not contacted (a recording)")
    return [
        ("binding_address", "string", f"0.0.0.0:{s.data_port}", "DATA_PORT on every address"),
        ("multicast_group", "string", MULTICAST_GROUP, "the vendor's default group"),
        ("interface_address", "string", s.interface_address,
         f"the host's address on the sensor network ({s.interface_from})"),
        ("fpga_target_address", "string", *register),
        ("stream_transport", "string", "unicast",
         "the sensor sends to this client only (the vendor's default)"),
        ("observer_only", "bool", False,
         "this driver is the sensor's one primary client (it configures the sensor and its clock)"),
        ("diagnostic_mode", "bool", False, "valid points only, as the vendor's default"),
        ("timestamp_mode", "int", 0 if s.time_mode == "sensor" else 1,
         "TIME_MODE sensor: the sensor's frame time (TIME_FROM_SENSOR)" if s.time_mode == "sensor"
         else "TIME_MODE host: the ROS clock (TIME_FROM_ROS)"),
        ("frame_id", "string", s.frame_id, "FRAME_ID"),
    ]


# The node's recording parameters (src/sensor_driver.cpp, getParams; all off by default). They are
# rendered only with RECORDING_FILE, so a live render stays exactly what it was.
RECORDING_PARAMETERS = {"recording_file": "string", "recording_loop": "bool",
                        "recording_stamps": "string", "recording_state_file": "string"}


def recording_parameters(s: Settings) -> list[tuple[str, str, object, str]]:
    """(name, type, value, why) of the recording-only parameters; empty for a live sensor."""
    rec = s.recording
    if rec is None:
        return []
    out: list[tuple[str, str, object, str]] = [
        ("recording_file", "string", rec.file,
         "RECORDING_FILE: played instead of a sensor (no client, no socket)"),
        ("recording_loop", "bool", rec.loop,
         "RECORDING_LOOP 1: again from the start at the end" if rec.loop
         else "RECORDING_LOOP 0: once, then the node stays up and publishes nothing"),
        ("recording_stamps", "string", rec.stamps,
         "RECORDING_STAMPS now: this host's clock, the recorded spacing" if rec.stamps == "now"
         else "RECORDING_STAMPS recorded: the frames' own recorded time"),
    ]
    if rec.state_file:
        out.append(("recording_state_file", "string", rec.state_file,
                    "RECORDING_STATE_FILE: playback state (playing/ended, loops_done)"))
    return out


def _yaml_value(kind: str, value: object) -> str:
    if kind == "bool":
        return "true" if value else "false"
    if kind == "int":
        return str(int(value))  # type: ignore[call-overload]
    return json.dumps(str(value))  # a double-quoted YAML string


def render(s: Settings) -> str:
    rec = s.recording
    lines = ["# Rendered from the environment by the voyant-driver image entrypoint; do not edit."]
    if rec is None:
        lines.append(
            f"# LIDAR_MODEL {s.model.key} = {s.model.label}; SENSOR_IP {s.sensor_ip}; the client "
            f"receives on port {s.data_port} ({s.interface_address}) and is the sensor's primary "
            "client")
    else:
        lines.append(
            f"# LIDAR_MODEL {s.model.key} = {s.model.label}; RECORDING_FILE {rec.file} "
            f"({rec.format}, {'in a loop' if rec.loop else 'played once, then the node stays up and publishes nothing'}): "
            "the node plays the file and contacts no sensor (no client, no socket; the client's "
            "parameters below are rendered as for the live sensor and not read)")
    lines.append(
        f"# TIME_MODE {s.time_mode}: " + ("the sensor's frame time (its clock disciplined to the "
                                          "host's)" if s.time_mode == "sensor" else
                                          "the host's ROS clock when the node publishes")
        + ("" if rec is None else "; with a recording the stamps follow RECORDING_STAMPS"))
    if rec is not None:
        lines.append("# RECORDING_STAMPS " + (
            "now: clouds are stamped with this host's clock, keeping the recorded spacing, never "
            "going backwards" if rec.stamps == "now" else
            "recorded: clouds carry the frames' own recorded time (each loop goes back in time)"))
        lines.append("# RECORDING_STATE_FILE " + (
            f"{rec.state_file}: playback state (playing/ended, loops_done) written there"
            if rec.state_file else "unset: no state file"))
        f = rec.facts
        if f.get("library_check"):
            lines.append(
                f"# Found: a recording written by voyant-api {f['written_by_api']}, device "
                f"{f['device_id']}, {f['points_in_first_frame']} points in the first frame, frames "
                f"{f['frame_period_s']:.3f} s apart (" + ("the whole file: " if f["whole_file_read"]
                                                           else "the first ")
                + f"{f['frames_read']} frames read), {f['bytes']} bytes")
        elif f:
            lines.append(f"# Found: the .vynt magic, {f['bytes']} bytes (voyant-api's own check "
                         "runs in the image only)")
    lines += [
        f"# topic {s.resolved_topic}, frame {s.frame_id}",
        "/**:",
        "  ros__parameters:",
    ]
    for name, kind, value, why in parameters(s) + recording_parameters(s):
        lines.append(f"    {name}: {_yaml_value(kind, value)}  # {why}")
    return "\n".join(lines) + "\n"


def node_argv(s: Settings) -> list[str]:
    argv = [DRIVER_NODE, "--ros-args"]
    if s.sensor_id:
        argv += ["-r", f"__ns:={s.namespace}"]
    argv += ["-r", f"{NODE_TOPIC}:={s.topic}", "--params-file", s.params_path]
    return argv


def describe(s: Settings) -> dict:
    return {
        "model": {"key": s.model.key, "label": s.model.label},
        "sensor_ip": s.sensor_ip,
        "data_port": s.data_port,
        "multicast_group": MULTICAST_GROUP,
        "interface_address": s.interface_address,
        "interface_from": s.interface_from,
        "sensor_register_address": dict((p[0], p[2]) for p in parameters(s))["fpga_target_address"],
        "topic": s.resolved_topic,
        "metadata_topic": s.namespace.rstrip("/") + "/device_metadata",
        "frame_id": s.frame_id,
        "time_mode": s.time_mode,
        "params_file": s.params_path,
        "parameters": {name: value for name, _, value, _ in
                       parameters(s) + recording_parameters(s)},
        "recording": None if s.recording is None else {
            "file": s.recording.file, "format": s.recording.format, "loop": s.recording.loop,
            "stamps": s.recording.stamps, "state_file": s.recording.state_file,
            "found": s.recording.facts, "sensor_contacted": False,
        },
        "argv": node_argv(s),
        "sources": dict(sorted(s.sources.items())),
    }


# --------------------------------------------------------------------------------------------
# Command line.
# --------------------------------------------------------------------------------------------


def refuse(problems: list[str], as_json: bool = False) -> int:
    if as_json:
        print(json.dumps({"refused": problems}, indent=2))
    for problem in problems:
        print(f"{PROG}: refusing to start: {problem}", file=sys.stderr)
    return EXIT_REFUSED


def write_params(s: Settings, text: str) -> None:
    os.makedirs(s.run_dir, mode=0o700, exist_ok=True)
    tmp = s.params_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, s.params_path)


def rfc3339(when: float) -> str:
    """UTC, whole seconds: 2026-12-08T11:12:04Z (the node writes the same form)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def write_state(path: str, doc: dict) -> None:
    """Write the playback state atomically: a temporary file in the same directory, fsync, then
    rename, so a reader sees the old or the new file, never a part. The node (C++,
    include/voyant_ros/recording_playback.hpp) does the same."""
    fs_path = STATE_FS_ROOT.rstrip("/") + "/" + path[len(STATE_DIR):]
    directory = os.path.dirname(fs_path)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(fs_path) + ".", suffix=".tmp",
                               dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(doc) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, fs_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def exec_env(env: Mapping[str, str]) -> dict[str, str]:
    """The driver's environment: ROS_HOME and ROS_LOG_DIR default under /tmp, so an arbitrary
    uid with a read-only root filesystem and a tmpfs on /tmp can log."""
    out = dict(env)
    out.setdefault("ROS_HOME", DEFAULT_ROS_HOME)
    out.setdefault("ROS_LOG_DIR", out["ROS_HOME"].rstrip("/") + "/log")
    return out


def _settings(env: Mapping[str, str], as_json: bool = False):
    """The settings with the recording (if any) inspected, or None and the exit code."""
    try:
        s = parse(env)
        problems = inspect(s)
        if problems:
            raise Refused(problems)
        return s, EXIT_OK
    except Refused as exc:
        return None, refuse(exc.problems, as_json)


def cmd_run(env: Mapping[str, str]) -> int:
    s, code = _settings(env)
    if s is None:
        return code
    child_env = exec_env(env)
    rec = s.recording
    if rec and rec.state_file:
        started = rfc3339(time.time())
        try:
            write_state(rec.state_file, {"state": "playing", "loops_done": 0,
                                         "started_at": started})
        except OSError as exc:
            return refuse([f"RECORDING_STATE_FILE={shown(rec.state_file)} cannot be written "
                           f"({exc.strerror}) as uid {os.getuid()}; accepted: a writable directory "
                           f"mounted at {STATE_DIR} (for example a tmpfs or a volume)"])
        child_env[STARTED_AT_ENV] = started
    try:
        write_params(s, render(s))
        os.makedirs(child_env["ROS_LOG_DIR"], exist_ok=True)
    except OSError as exc:
        return refuse([f"cannot write {exc.filename or s.run_dir} ({exc.strerror}) as uid "
                       f"{os.getuid()}; accepted: a writable /tmp, for example docker run "
                       "--tmpfs /tmp or compose 'tmpfs: [/tmp]' with a read-only root filesystem "
                       "(or point VOYANT_RUN_DIR and ROS_LOG_DIR at a writable volume)"])
    if rec:
        print(f"{PROG}: {s.model.label} recording {rec.file} ({rec.format}, "
              f"{'loop' if rec.loop else 'once'}, stamps {rec.stamps}), no sensor contacted, topic "
              f"{s.resolved_topic}, frame {s.frame_id}, parameters {s.params_path}",
              file=sys.stderr, flush=True)
    else:
        print(f"{PROG}: {s.model.label} at {s.sensor_ip}: port {s.data_port} on "
              f"{s.interface_address} ({s.interface_from}), topic "
              f"{s.resolved_topic}, frame {s.frame_id}, time {s.time_mode}, parameters "
              f"{s.params_path}", file=sys.stderr, flush=True)
    argv = node_argv(s)
    try:
        os.execve(argv[0], argv, child_env)
    except OSError as exc:
        print(f"{PROG}: cannot start the driver {argv[0]}: {exc.strerror} (a broken image)",
              file=sys.stderr)
    return EXIT_REFUSED  # reached only when execve failed


def cmd_check(env: Mapping[str, str], as_json: bool) -> int:
    s, code = _settings(env, as_json)
    if s is None:
        return code
    if as_json:
        out = describe(s)
        out["params_yaml"] = render(s)
        print(json.dumps(out, indent=2))
    else:
        sys.stdout.write(render(s))
        print("# exec: " + " ".join(node_argv(s)))
    return EXIT_OK


_DECLARE_RE = re.compile(r'declare_parameter<\s*(std::string|bool|int)\s*>\(\s*"([a-z_]+)"')
_TYPES = {"std::string": "string", "bool": "bool", "int": "int"}


def declared_parameters(source: str) -> dict[str, str]:
    """name -> type of every parameter the node declares (src/sensor_driver.cpp)."""
    return {name: _TYPES[kind] for kind, name in _DECLARE_RE.findall(source)}


def contract_problems(source: str) -> list[str]:
    """What in the driver source no longer matches what the contract sets."""
    problems = []
    declared = declared_parameters(source)
    sample = parse({"LIDAR_MODEL": "carbon", "SENSOR_IP": "192.168.1.20",
                    "HOST_IP": "192.168.1.100"})
    for name, kind, _, _ in parameters(sample):
        if declared.get(name) != kind:
            problems.append(f"the node declares {name} as {declared.get(name)}, the contract sets "
                            f"a {kind}")
    for name, kind in RECORDING_PARAMETERS.items():
        if declared.get(name) != kind:
            problems.append(f"the node declares {name} as {declared.get(name)}, the contract sets "
                            f"a {kind} with a recording")
    recording = parse({"LIDAR_MODEL": "carbon", "RECORDING_FILE": RECORDINGS_DIR + "selfcheck.vynt",
                       "RECORDING_FORMAT": "vynt",
                       "RECORDING_STATE_FILE": STATE_DIR + "selfcheck.json"})
    if {p[0]: p[1] for p in recording_parameters(recording)} != RECORDING_PARAMETERS:
        problems.append("the recording parameters the contract renders are not "
                        f"{', '.join(RECORDING_PARAMETERS)}")
    for name in sorted(set(declared) - {p[0] for p in parameters(sample)}
                       - set(RECORDING_PARAMETERS)):
        problems.append(f"the node declares {name}, which the contract does not set")
    if f'create_publisher<sensor_msgs::msg::PointCloud2>("{NODE_TOPIC}"' not in source:
        problems.append(f"the node no longer publishes its cloud on '{NODE_TOPIC}'")
    return problems


def cmd_selfcheck(env: Mapping[str, str]) -> int:
    """The parameters the contract sets are exactly the ones the node in this image declares,
    with the same types, and the node binary is there."""
    with open(DRIVER_SOURCE, encoding="utf-8") as handle:
        problems = contract_problems(handle.read())
    if not os.access(DRIVER_NODE, os.X_OK):
        problems.append(f"{DRIVER_NODE} is missing or not executable")
    # The recording check runs voyant-api's playback on this platform: it must say, as JSON, that
    # a file that is not there cannot be opened.
    found = run_probe("/nonexistent/selfcheck.vynt")
    if found is None:
        problems.append(f"{PROBE_TOOL} is missing or not executable")
    elif found.get("ok") is not False or "voyant_recording_probe" in str(found.get("error")):
        problems.append(f"{PROBE_TOOL} did not answer for a missing file as expected: {found}")
    if problems:
        for problem in problems:
            print(f"{PROG}: selfcheck failed: {problem}", file=sys.stderr)
        return EXIT_REFUSED
    print(f"{PROG}: selfcheck ok: the contract's parameters (live and recording) match "
          f"{DRIVER_SOURCE}; {DRIVER_NODE} present; {PROBE_TOOL} runs")
    return EXIT_OK


USAGE = (f"usage: {PROG} [run | check [--json] | selfcheck]  (configuration from the environment; "
         "see docs/METROLLA_DRIVER_CONTRACT.md)")


def main(argv: list[str], env: Mapping[str, str]) -> int:
    if not argv or argv == ["run"]:
        return cmd_run(env)
    if argv[0] == "check" and argv[1:] in ([], ["--json"]):
        return cmd_check(env, argv[1:] == ["--json"])
    if argv == ["selfcheck"]:
        return cmd_selfcheck(env)
    if argv[0] in ("-h", "--help", "help"):
        print(USAGE)
        return EXIT_OK
    print(f"{PROG}: unknown command {shown(' '.join(argv))}; {USAGE}. To run something else in "
          "this image, override the entrypoint", file=sys.stderr)
    return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
