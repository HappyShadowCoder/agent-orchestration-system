"""Isolated Docker test runner for target GitHub Pull Requests.

Clones the PR head commit shallowly on the host (never passing GitHub tokens or the
Docker socket inside the container) and executes pytest inside an ephemeral,
non-root, capability-dropped, network-isolated container:
    docker run --rm --name <id> --network none --user 65534:65534
        --cap-drop ALL --security-opt no-new-privileges
        --memory 512m --cpus 1 --pids-limit 128
        --read-only --tmpfs /tmp:rw,noexec,nosuid,size=128m
        -v <clone_dir>:/repo:ro -w /repo <AOS_SANDBOX_IMAGE> pytest -p no:cacheprovider ...

If Docker or pytest inside the sandbox image is unavailable, returns an honest
`skipped` status explaining why—never silently runs AOS Triage's own tests.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

_REPO_FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_DEFAULT_SANDBOX_IMAGE = os.environ.get("AOS_SANDBOX_IMAGE", "python:3.11-slim")


def _has_pytest_files(repo_dir: Path) -> bool:
    for pattern in ("test_*.py", "*_test.py"):
        if any(repo_dir.rglob(pattern)):
            return True
    tests_dir = repo_dir / "tests"
    return tests_dir.is_dir() and any(tests_dir.rglob("*.py"))


def _image_has_pytest(image: str) -> bool:
    try:
        probe = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", image, "python3", "-c", "import pytest"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            start_new_session=True,
        )
        return probe.returncode == 0
    except Exception:
        return False


def _kill_container(container_name: str) -> None:
    """Force-stop an orphaned container after CLI timeout so it cannot keep running."""
    try:
        subprocess.run(
            ["docker", "kill", container_name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except Exception:
        pass


def run_pytest_in_container(
    repo_dir: Path,
    label: str,
    timeout_seconds: int = 60,
    image: str | None = None,
) -> dict[str, Any]:
    """Run pytest against a local directory inside a locked-down Docker container."""
    if not shutil.which("docker"):
        return {
            "status": "skipped",
            "exit_code": None,
            "summary": "Docker CLI is not installed; skipped isolated target-repo test execution.",
        }

    sandbox_image = image or os.environ.get("AOS_SANDBOX_IMAGE", _DEFAULT_SANDBOX_IMAGE)
    if not _image_has_pytest(sandbox_image):
        return {
            "status": "skipped",
            "exit_code": None,
            "summary": (
                f"Sandbox image '{sandbox_image}' does not have pytest pre-installed. "
                "Build Dockerfile.sandbox (with pytest + repo deps) and set AOS_SANDBOX_IMAGE."
            ),
        }

    if not _has_pytest_files(repo_dir):
        return {
            "status": "no_tests",
            "exit_code": 5,
            "summary": f"No pytest test files found in {label}.",
        }

    container_name = f"aos-sbx-{uuid.uuid4().hex[:12]}"
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--network",
        "none",
        "--user",
        "65534:65534",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        "512m",
        "--cpus",
        "1",
        "--pids-limit",
        "128",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=128m",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "HOME=/tmp",
        "-v",
        f"{repo_dir}:/repo:ro",
        "-w",
        "/repo",
        sandbox_image,
        "python3",
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-q",
        "--tb=short",
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            start_new_session=True,
        )
        output = (proc.stdout + "\n" + proc.stderr).strip()
        status = "passed" if proc.returncode == 0 else ("no_tests" if proc.returncode == 5 else "failed")
        return {
            "status": status,
            "exit_code": proc.returncode,
            "summary": f"[sandbox:{sandbox_image}] {output[-1400:] if output else 'No output'}",
        }
    except subprocess.TimeoutExpired:
        _kill_container(container_name)
        return {
            "status": "timeout",
            "exit_code": -1,
            "summary": f"Isolated container pytest timed out after {timeout_seconds}s on {label} (container killed).",
        }


def run_target_repo_tests(
    repo_full_name: str,
    pr_number: int | None = None,
    github_token: str | None = None,
    timeout_seconds: int = 60,
    image: str | None = None,
) -> dict[str, Any]:
    """Shallow-clone the target PR and execute its pytest suite inside an isolated container."""
    if not repo_full_name or not _REPO_FULL_NAME_RE.match(repo_full_name):
        return {
            "status": "skipped",
            "exit_code": None,
            "summary": f"Invalid repository identifier: '{repo_full_name}'.",
        }

    if not shutil.which("docker"):
        return {
            "status": "skipped",
            "exit_code": None,
            "summary": "Docker CLI is not installed; skipped isolated target-repo test execution.",
        }

    sandbox_image = image or os.environ.get("AOS_SANDBOX_IMAGE", _DEFAULT_SANDBOX_IMAGE)
    if not _image_has_pytest(sandbox_image):
        return {
            "status": "skipped",
            "exit_code": None,
            "summary": (
                f"Sandbox image '{sandbox_image}' does not have pytest pre-installed. "
                "Build Dockerfile.sandbox (with pytest + repo deps) and set AOS_SANDBOX_IMAGE."
            ),
        }

    if github_token:
        clone_url = f"https://x-access-token:{github_token}@github.com/{repo_full_name}.git"
    else:
        clone_url = f"https://github.com/{repo_full_name}.git"

    with tempfile.TemporaryDirectory(prefix="aos_pr_sandbox_") as tmpdir:
        repo_dir = Path(tmpdir) / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                ["git", "init", "-q", str(repo_dir)],
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
            ref = f"refs/pull/{pr_number}/head" if pr_number else "HEAD"
            fetch = subprocess.run(
                ["git", "-C", str(repo_dir), "fetch", "--depth", "1", clone_url, ref],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=45,
                start_new_session=True,
            )
            if fetch.returncode != 0:
                err = (fetch.stderr or "").replace(github_token or "", "***") if github_token else (fetch.stderr or "")
                return {
                    "status": "skipped",
                    "exit_code": fetch.returncode,
                    "summary": f"Could not fetch PR ref '{ref}' from {repo_full_name}: {err.strip()[:400]}",
                }
            subprocess.run(
                ["git", "-C", str(repo_dir), "checkout", "-q", "FETCH_HEAD"],
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "timeout",
                "exit_code": -1,
                "summary": f"Timed out cloning {repo_full_name} ({ref}).",
            }
        except Exception as exc:
            msg = str(exc).replace(github_token or "", "***") if github_token else str(exc)
            return {
                "status": "skipped",
                "exit_code": None,
                "summary": f"Failed to prepare target repo checkout: {msg[:400]}",
            }

        return run_pytest_in_container(
            repo_dir=repo_dir,
            label=f"{repo_full_name}#{pr_number or 'head'}",
            timeout_seconds=timeout_seconds,
            image=sandbox_image,
        )
