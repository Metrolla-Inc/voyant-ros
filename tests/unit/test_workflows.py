"""The image workflow's tag step (.github/workflows/docker-image.yml), run with bash: images are
pushed only for tags named v<vendor version>-metrolla.<n> (owner, 22 Nov 2026: Metrolla tags never
reuse a vendor's tag; Voyant's own tags are v0.x and v1.0.x), from the tagged commit. The other
workflow guards are in tests/regression/test_past_bugs.py."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "docker-image.yml"
SHA = "0123456789abcdef0123456789abcdef01234567"


def _tag_step_script() -> str:
    doc = yaml.safe_load(WORKFLOW.read_text())
    job = doc["jobs"]["build-and-push"]
    return next(s for s in job["steps"] if s.get("id") == "tag")["run"]


def _run_tag_step(tmp_path, ref_name, ref_type="tag", head=SHA):
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "git").write_text(f"#!/bin/sh\necho {head}\n")
    (fake / "git").chmod(0o755)
    out = tmp_path / "out"
    out.write_text("")
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", REF_TYPE=ref_type,
               REF_NAME=ref_name, GITHUB_SHA=SHA, GITHUB_OUTPUT=str(out))
    proc = subprocess.run(["bash", "-e", "-c", _tag_step_script()], env=env, capture_output=True,
                          text=True, check=False)
    return proc.returncode, out.read_text(), proc.stderr


def test_tag_names_metrolla_pattern(tmp_path):
    """Owner, 22 Nov 2026: Metrolla tags are v<vendor version>-metrolla.<n> and never reuse a
    vendor's tag; the push job accepts exactly that and pushes the image under the same name. The
    first Voyant Carbon image is v1.0.1-metrolla.1."""
    for good in ("v1.0.1-metrolla.1", "v1.0.1-metrolla.12", "v1.0.0-metrolla.1",
                 "vjazzy-0.15.1-metrolla.1"):
        code, out, err = _run_tag_step(tmp_path, good)
        assert code == 0, (good, err)
        assert out == f"tag={good}\n"
    # Voyant's own tags (v1.0.1, v0.4.4), this fork's old tags (v0.0.1, v0.0.2) and near misses.
    for bad in ("v1.0.1", "v0.4.4", "v0.0.1", "v0.0.2", "v1.0.0-metrolla", "v1.0.1-metrolla.0",
                "v1.0.1-metrolla.1-rc", "1.0.1-metrolla.1", "v-metrolla.1", "v1.0.1-Metrolla.1"):
        code, out, err = _run_tag_step(tmp_path, bad)
        assert code == 1 and out == "", bad
        assert "v<vendor version>-metrolla.<n>" in err
    code, _, err = _run_tag_step(tmp_path, "main", ref_type="branch")
    assert code == 1 and "tags only" in err


def test_tag_step_refuses_a_checkout_that_is_not_the_tagged_commit(tmp_path):
    code, out, err = _run_tag_step(tmp_path, "v1.0.1-metrolla.1", head="f" * 40)
    assert code == 1 and out == "" and "not the tagged commit" in err


def test_no_overwrite_check_comes_before_any_push():
    """The tag is checked and an existing image tag refused before any platform is pushed; the index job checks
    again just before it tags (a tag pushed meanwhile is never overwritten)."""
    doc = yaml.safe_load(WORKFLOW.read_text())
    names = [s.get("name", "") for s in doc["jobs"]["build-and-push"]["steps"]]
    assert names.index("Compute the image tag from the git tag") < names.index("Refuse to overwrite an existing image tag")
    assert doc["jobs"]["push-platform"]["needs"] == "build-and-push"
    assert doc["jobs"]["push-index"]["needs"] == ["build-and-push", "push-platform"]
    tag_step = next(s for s in doc["jobs"]["push-index"]["steps"] if s.get("name") == "Tag the index (never over an existing tag)")
    assert tag_step["run"].index("already exists") < tag_step["run"].index("imagetools create")


def test_each_platform_builds_natively_on_a_github_hosted_runner():
    """From v1.0.1-metrolla.2 (owner, 29 Nov 2026: arm64 in the 2.3.0 beta): pull requests and tags build each
    platform natively on GitHub-hosted runners (ubuntu-24.04, ubuntu-24.04-arm), no QEMU. Only GitHub-hosted: the
    repository is public, and self-hosted runners serve private repositories only (coordinator, 29 Nov 2026). A tag
    pushes each by digest and one job tags the index of both and records its and each platform's digest."""
    text = WORKFLOW.read_text()
    doc = yaml.safe_load(text)
    for name in ("build", "push-platform"):
        job = doc["jobs"][name]
        assert job["strategy"]["matrix"]["include"] == [
            {"platform": "linux/amd64", "arch": "amd64", "runner": "ubuntu-24.04"},
            {"platform": "linux/arm64", "arch": "arm64", "runner": "ubuntu-24.04-arm"}], name
        assert job["runs-on"] == "${{ matrix.runner }}", name
    push = next(s for s in doc["jobs"]["push-platform"]["steps"] if s.get("id") == "build")
    assert push["with"]["platforms"] == "${{ matrix.platform }}"
    assert "push-by-digest=true" in push["with"]["outputs"]
    assert "setup-qemu-action" not in text
    index = doc["jobs"]["push-index"]
    assert index["runs-on"] == "ubuntu-24.04" and doc["jobs"]["build-and-push"]["runs-on"] == "ubuntu-24.04"
    run = "\n".join(s.get("run", "") for s in index["steps"])
    assert 'imagetools create -t "$IMAGE" "$REPO@$(cat digests/amd64)" "$REPO@$(cat digests/arm64)"' in run
    assert 'imagetools inspect --raw "$IMAGE@$DIGEST"' in run and "Platform manifests:" in run


def test_no_self_hosted_runner_for_this_public_repository():
    """A pull request to a public repository must never run on Metrolla's machines: no runner variable, no
    self-hosted label, in any workflow."""
    for path in (REPO / ".github" / "workflows").glob("*.yml"):
        text = path.read_text()
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        assert "METROLLA_RUNNER" not in code and "self-hosted" not in code, path.name
        for job in (yaml.safe_load(text).get("jobs") or {}).values():
            runs_on = job.get("runs-on")
            # a GitHub-hosted label (ubuntu-latest, ubuntu-24.04, ubuntu-24.04-arm) or this file's matrix of them
            assert runs_on == "${{ matrix.runner }}" or (isinstance(runs_on, str) and runs_on.startswith("ubuntu-")), \
                (path.name, runs_on)
        for runner in re.findall(r"runner: (\S+)", text):
            assert runner.startswith("ubuntu-"), (path.name, runner)
