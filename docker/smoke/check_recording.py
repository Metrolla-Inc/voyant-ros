#!/usr/bin/env python3
"""Subscribe to the point cloud the driver publishes from a recording (inside the image, in the
driver's network namespace, as its uid) and match every cloud with a frame of the recording, as
listed by its reference file (vynt_writer.cpp, or frame_dump-style lines made from the file).

Usage: check_recording.py --topic T --frame F --reference FILE --stamps now|recorded --rate HZ
                          [--metadata-topic M] [--device D] [--clouds N] [--timeout S]
                          [--loops] [--no-order]
       check_recording.py --topic T --frame F --reference FILE --stamps now --rate HZ --silence S
Prints a JSON report; exit 0 when every check passed, 1 otherwise.

--silence S: listen for S seconds and fail if any cloud arrives (after a single play ended).

Checks: sensor_msgs/PointCloud2 with frame F and the live layout (check_cloud.py: the same
fields, offsets, point_step 48, height 1, is_dense false); every cloud is one frame of the
recording, its valid points value for value and in order (FNV-1a over the 37 bytes per point the
writer hashed), and nothing but valid points; the clouds follow the recording's frame order
without a frame missing or repeated, wrapping to the first frame after the last (--loops: at
least one wrap must be seen; --no-order skips the order, for a reference that is a part of the
file); the clouds arrive at the recording's own rate (--rate, within 20 %), not as fast as the file
reads; --stamps recorded: each stamp is exactly the frame's recorded time; --stamps now: each stamp
is the host's clock (within 0.5 s before the cloud arrived), strictly later than the one before
also across the loop seam, and inside one play exactly the recorded spacing apart; the latched
device metadata names the recording's device, voyant-api 1.0.1 and the API that wrote the file.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import PointCloud2

from check_cloud import API_VERSION, FIELDS, POINT_STEP, VALID, fnv, read_reference, records


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    ap.add_argument("--frame", required=True)
    ap.add_argument("--reference", required=True)
    ap.add_argument("--stamps", required=True, choices=["now", "recorded"])
    ap.add_argument("--rate", type=float, required=True)
    ap.add_argument("--metadata-topic")
    ap.add_argument("--device")
    ap.add_argument("--clouds", type=int, default=40)
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--loops", action="store_true")
    ap.add_argument("--no-order", action="store_true")
    ap.add_argument("--silence", type=float)
    args = ap.parse_args()

    got: list[tuple[float, PointCloud2]] = []
    meta = []
    rclpy.init()
    node = Node("voyant_smoke_recording_check")
    qos = QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE,
                     history=HistoryPolicy.KEEP_LAST)
    node.create_subscription(PointCloud2, args.topic, lambda m: got.append((time.time(), m)), qos)
    if args.metadata_topic:
        from voyant_ros.msg import VoyantDeviceMetadata  # noqa: PLC0415 - from the workspace
        latched = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                             history=HistoryPolicy.KEEP_LAST,
                             durability=DurabilityPolicy.TRANSIENT_LOCAL)
        node.create_subscription(VoyantDeviceMetadata, args.metadata_topic, meta.append, latched)
    if args.silence is not None:
        deadline = time.time() + args.silence
        while time.time() < deadline:
            rclpy.spin_once(node, timeout_sec=0.05)
        publishers = node.count_publishers(args.topic)
        node.destroy_node()
        rclpy.shutdown()
        problems = []
        if got:
            problems.append(f"{len(got)} clouds on {args.topic} in {args.silence:g} s of silence")
        if publishers != 1:
            problems.append(f"{publishers} publishers on {args.topic}: the node should still be up")
        print(json.dumps({"topic": args.topic, "listened_s": args.silence, "received": len(got),
                          "publishers": publishers, "problems": problems}, indent=1))
        return 1 if problems else 0
    deadline = time.time() + args.timeout
    while time.time() < deadline and (len(got) < args.clouds or
                                      (args.metadata_topic and not meta)):
        rclpy.spin_once(node, timeout_sec=0.05)
    node.destroy_node()
    rclpy.shutdown()

    problems: list[str] = []
    report: dict = {"topic": args.topic, "stamps": args.stamps, "received": len(got)}
    if len(got) < args.clouds:
        problems.append(f"received {len(got)} of {args.clouds} clouds on {args.topic} in "
                        f"{args.timeout:.0f} s")
    reference = read_reference(args.reference)
    position = {}
    for i, frame in enumerate(reference):
        position.setdefault(frame["fnv_ok"], i)
    report["reference_frames"] = len(reference)
    period = 1.0 / args.rate

    matched: list[tuple[int, float, int, int]] = []  # reference position, arrival, sec, nsec
    for arrival, msg in got:
        fields = [(f.name, f.offset, f.datatype, f.count) for f in msg.fields]
        report.setdefault("frame_id", msg.header.frame_id)
        report.setdefault("layout", {"width": msg.width, "height": msg.height,
                                     "point_step": msg.point_step, "fields": fields,
                                     "is_dense": msg.is_dense})
        if msg.header.frame_id != args.frame:
            problems.append(f"frame_id {msg.header.frame_id!r}, expected {args.frame!r}")
            break
        if fields != FIELDS or msg.point_step != POINT_STEP or msg.height != 1 or msg.is_dense:
            problems.append(f"layout {fields} point_step {msg.point_step} height {msg.height} "
                            f"is_dense {msg.is_dense}")
            break
        data = bytes(msg.data)
        if len(data) != msg.width * POINT_STEP:
            problems.append(f"{len(data)} bytes of data for width {msg.width}")
            continue
        if any(data[i * POINT_STEP + 24] != VALID for i in range(msg.width)):
            problems.append("a point with drop_reason other than valid (1) was published")
        sec, nsec = msg.header.stamp.sec, msg.header.stamp.nanosec
        where = position.get(fnv(records(data, msg.width)))
        if where is None:
            problems.append(f"cloud of {msg.width} points stamped {sec}.{nsec:09d} is no frame of "
                            "the recording")
            continue
        frame = reference[where]
        if msg.width != frame["n_ok"]:
            problems.append(f"cloud of {msg.width} points, frame {frame['index']} has "
                            f"{frame['n_ok']} valid of {frame['n_all']}")
        matched.append((where, arrival, sec, nsec))
        if args.stamps == "recorded" and (sec, nsec) != (frame["sec"], frame["nsec"]):
            problems.append(f"stamp {sec}.{nsec:09d} is not frame {frame['index']}'s recorded time "
                            f"{frame['sec']}.{frame['nsec']:09d}")
    report["matched"] = len(matched)
    report["points"] = sorted({reference[m[0]]["n_ok"] for m in matched})[:3]
    report["points_in_file"] = sorted({reference[m[0]]["n_all"] for m in matched})[:3]

    # Order: the recording's frames one after the other, the first after the last.
    wraps = 0
    for (a, *_), (b, *_) in zip(matched, matched[1:]):
        if b < a:
            wraps += 1
        if not args.no_order and b != (a + 1) % len(reference):
            problems.append(f"after frame {reference[a]['index']} came frame "
                            f"{reference[b]['index']}, not the next frame of the recording")
    report["wraps"] = wraps
    if args.loops and wraps < 1:
        problems.append("the recording was not played a second time (no wrap to its first frame)")

    # Rate: the recording's own, by arrival.
    if len(matched) >= 2:
        spans = [b[1] - a[1] for a, b in zip(matched, matched[1:])]
        rate = (len(matched) - 1) / (matched[-1][1] - matched[0][1])
        report["rate_hz"] = round(rate, 2)
        report["arrival_gap_s"] = {"min": round(min(spans), 4), "max": round(max(spans), 4)}
        if not 0.8 * args.rate <= rate <= 1.2 * args.rate:
            problems.append(f"clouds arrive at {rate:.2f} Hz, the recording is {args.rate:g} Hz")
        if max(spans) > 3 * period:
            problems.append(f"a gap of {max(spans):.3f} s between clouds ({period:.3f} s expected)")

    # Stamps.
    stamps = [sec + nsec * 1e-9 for _, _, sec, nsec in matched]
    exact = [sec * 1_000_000_000 + nsec for _, _, sec, nsec in matched]
    if args.stamps == "now" and matched:
        lags = [arrival - stamp for (_, arrival, _, _), stamp in zip(matched, stamps)]
        report["arrival_minus_stamp_s"] = {"min": round(min(lags), 4), "max": round(max(lags), 4)}
        if not all(-0.02 <= lag <= 0.5 for lag in lags):
            problems.append(f"host stamps are not the host's clock: arrival - stamp between "
                            f"{min(lags):.3f} and {max(lags):.3f} s")
        if any(b <= a for a, b in zip(exact, exact[1:])):
            problems.append("a stamp is not later than the one before it")
        recorded = [reference[m[0]]["sec"] * 1_000_000_000 + reference[m[0]]["nsec"] for m in matched]
        inside = [abs((b - a) - (rb - ra)) for a, b, ra, rb, (pa, *_), (pb, *_)
                  in zip(exact, exact[1:], recorded, recorded[1:], matched, matched[1:]) if pb > pa]
        seams = [(b - a) * 1e-9 for a, b, (pa, *_), (pb, *_)
                 in zip(exact, exact[1:], matched, matched[1:]) if pb < pa]
        report["spacing_error_ns_max"] = max(inside) if inside else None
        report["seam_gaps_s"] = [round(s, 4) for s in seams]
        if inside and max(inside) > 1000:
            problems.append(f"host stamps are not the recorded spacing apart (off by up to "
                            f"{max(inside)} ns)")
        if any(not 0.0 < s <= 3 * period for s in seams):
            problems.append(f"stamps across the loop seam are {seams} s apart "
                            f"(about {period:.3f} s expected)")
    report["first_stamps"] = [f"{sec}.{nsec:09d}" for _, _, sec, nsec in matched[:3]]

    if args.metadata_topic:
        if not meta:
            problems.append(f"no device metadata on {args.metadata_topic}")
        else:
            m = meta[0]
            report["metadata"] = {
                "device_id": m.device_id, "frame_id": m.header.frame_id,
                "api_version": m.api_version,
                "interface_contract_version": m.interface_contract_version,
                "recording_api_version": m.recording_api_version}
            devices = {f["device"] for f in reference} if args.device is None else {args.device}
            if m.device_id not in devices or m.header.frame_id != args.frame or \
                    m.api_version != API_VERSION or not m.recording_api_version:
                problems.append(f"metadata {report['metadata']}, expected device in {devices}, api "
                                f"{API_VERSION} and a recording API version")
    report["problems"] = problems
    print(json.dumps(report, indent=1))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
