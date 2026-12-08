"""Contract goldens: `check` (and `check --json`) output of docker/voyant_env.py for each
environment in cases/*.env, accepted and refused. Accepted cases set HOST_IP or use a loopback
SENSOR_IP, so the output is the same on every machine (the route to 127.x is 127.0.0.1). The smoke
test runs the same cases in the built image and compares them with these files byte for byte.
REGEN=1 rewrites them.

Recording cases (recording-*, refused-recording-*) read a recordings directory made as the
smoke test makes it: the files of tests/fixtures/recordings, synthetic.vynt (in the smoke test
written by voyant-api's recorder, 12 frames of 128 points; here a file of the same size with the
.vynt magic, since only the magic and the size are read outside the image) and broken.vynt (the
magic and 60 zero bytes). Outside the image
there is no voyant-api, so the library's part of the start-up check (voyant_recording_probe) is
stood in for by what the tool printed in the image (recording_probe.json, which the smoke test
compares with the real tool's answer); in the image the real tool runs, and the output must still
equal these goldens byte for byte."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

import voyant_env
from contract_run import read_case, record
from harness import IMAGE_ENV

HERE = Path(__file__).resolve().parent
CASES = sorted((HERE / "cases").glob("*.env"))
FIXTURES = HERE.parent / "fixtures" / "recordings"
RECORDED = json.loads((HERE / "recording_probe.json").read_text())


def recordings_directory(root: Path) -> Path:
    """The smoke test's recordings directory, without voyant-api."""
    shutil.copytree(FIXTURES, root)
    size = RECORDED["synthetic.vynt"]["bytes"]
    (root / "synthetic.vynt").write_bytes(voyant_env.VYNT_MAGIC + bytes(size - 4))
    (root / "broken.vynt").write_bytes(voyant_env.VYNT_MAGIC + bytes(60))  # nothing after the magic
    (root / "site").mkdir()
    (root / "site" / "synthetic-copy.vynt").symlink_to("../synthetic.vynt")
    return root


def recorded_probe(fs_path: str):
    """What voyant_recording_probe printed for this file in the image."""
    return RECORDED[os.path.basename(os.path.realpath(fs_path))]["probe"]


@pytest.fixture(autouse=True)
def image_paths(monkeypatch, tmp_path):
    root = recordings_directory(tmp_path / "recordings")
    monkeypatch.setattr(voyant_env, "RECORDINGS_FS_ROOT", str(root) + "/")
    monkeypatch.setattr(voyant_env, "run_probe", recorded_probe)


def test_cases_exist():
    assert len(CASES) >= 15
    assert sum(c.stem.startswith("refused-") for c in CASES) >= 10
    assert sum(c.stem.startswith("recording-") for c in CASES) >= 3
    assert sum(c.stem.startswith("refused-recording-") for c in CASES) >= 8


@pytest.mark.parametrize("case", CASES, ids=[c.stem for c in CASES])
@pytest.mark.parametrize("argv", [["check"], ["check", "--json"]], ids=["text", "json"])
def test_contract_golden(case, argv):
    env = read_case(case)
    env.setdefault("METROLLA_DRIVER_CONTRACT", "1")  # as the image gets it
    env = {**IMAGE_ENV, **env}  # the Dockerfile's ENV is in every container's environment
    got = record(argv, env)
    golden = HERE / "golden" / "contract" / f"{case.stem}{'.json' if '--json' in argv else ''}.golden"
    if os.environ.get("REGEN"):
        golden.write_text(got)
    assert got == golden.read_text()
    refused = case.stem.startswith("refused-")
    assert got.startswith("exit: 1\n" if refused else "exit: 0\n")
