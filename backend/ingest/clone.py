"""Clone a public GitHub repo into a temporary directory."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from backend.config import settings

# Public GitHub HTTPS URLs only, for now. No SSH, no other hosts, no credentials
# embedded in the URL.
_GITHUB_URL = re.compile(
    r"^https://(?:www\.)?github\.com/"
    r"(?P<owner>[A-Za-z0-9_.-]+)/"
    r"(?P<name>[A-Za-z0-9_.-]+?)"
    r"(?:\.git)?/?$"
)


class CloneError(RuntimeError):
    pass


@dataclass(frozen=True)
class ClonedRepo:
    url: str
    owner: str
    name: str
    path: Path
    commit_sha: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


def normalize_repo_url(url: str) -> tuple[str, str, str]:
    """Validate a repo URL and return (canonical_url, owner, name)."""
    match = _GITHUB_URL.match(url.strip())
    if not match:
        raise CloneError(
            f"Not a supported repo URL: {url!r}. "
            "Phase 1 accepts public https://github.com/<owner>/<repo> URLs only."
        )
    owner, name = match["owner"], match["name"]
    return f"https://github.com/{owner}/{name}", owner, name


def _run_git(args: list[str], cwd: Path | None = None) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=settings.clone_timeout_seconds,
            # Never let git prompt for credentials on a private/missing repo.
            env={"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true", "PATH": "/usr/bin:/bin:/usr/local/bin"},
        )
    except subprocess.TimeoutExpired as exc:
        raise CloneError(f"git {args[0]} timed out after {settings.clone_timeout_seconds}s") from exc
    if proc.returncode != 0:
        raise CloneError(f"git {args[0]} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def clone_repo(url: str, dest: Path) -> ClonedRepo:
    """Shallow-clone `url` into `dest` (which must not already exist)."""
    canonical, owner, name = normalize_repo_url(url)
    dest = Path(dest)
    _run_git(["clone", "--depth", str(settings.clone_depth), "--quiet", canonical, str(dest)])
    commit_sha = _run_git(["rev-parse", "HEAD"], cwd=dest)
    return ClonedRepo(url=canonical, owner=owner, name=name, path=dest, commit_sha=commit_sha)


@contextmanager
def cloned_repo(url: str) -> Iterator[ClonedRepo]:
    """Clone into a temp dir and clean it up when the block exits."""
    tmpdir = Path(tempfile.mkdtemp(prefix="pathai-"))
    try:
        yield clone_repo(url, tmpdir / "repo")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
