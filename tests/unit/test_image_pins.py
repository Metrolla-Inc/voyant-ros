"""What the release needs of the image (29 Nov 2026): the base pinned by its multi-platform index digest,
voyant-api pinned by version and sha256, and every LIDAR_MODEL the contract takes named in the
com.metrolla.driver.models label (read by metrolla-edge)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCKERFILE = (REPO / "Dockerfile").read_text()


def test_the_base_is_pinned_by_its_index_digest_for_jazzy():
    assert re.findall(r"^FROM (\S+)", DOCKERFILE, re.M) == [
        "ros:${ROS_DISTRO}-ros-core@sha256:d0b8e70ceecc98a1d475c6b9ca96de9c90bf4e91e7163bf4c7543b794ff7d1f2"]
    # With a digest, Docker pulls the digest whatever the tag says: ROS_DISTRO must name the same distribution.
    assert re.search(r"^ARG ROS_DISTRO=jazzy$", DOCKERFILE, re.M)
    workflow = (REPO / ".github" / "workflows" / "docker-image.yml").read_text()
    assert re.findall(r"ROS_DISTRO=(\S+)", workflow) == ["jazzy", "jazzy"]


def test_voyant_api_is_pinned_by_version_and_sha256():
    assert re.search(r"^ARG VOYANT_API_VERSION=1\.0\.1$", DOCKERFILE, re.M)
    assert re.search(r"^ARG VOYANT_API_SHA256=[0-9a-f]{64}$", DOCKERFILE, re.M)
    assert 'sha256sum -c /tmp/voyant-api.sha256' in DOCKERFILE
    assert "releases/latest" not in DOCKERFILE and "/latest/download" not in DOCKERFILE   # never the "latest" release URL


def test_the_models_label_names_every_model_the_contract_takes():
    label = re.search(r'^LABEL com\.metrolla\.driver\.models="([^"]*)"', DOCKERFILE, re.M).group(1)
    spec = importlib.util.spec_from_file_location("voyant_env_models", REPO / "docker" / "voyant_env.py")
    env = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = env
    spec.loader.exec_module(env)
    assert label.split(",") == sorted(env.MODELS)
