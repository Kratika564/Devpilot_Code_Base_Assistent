from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from urllib.parse import urlparse
import uuid

from git import BadName, Git, GitCommandError, Repo

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_RAW_STORAGE_DIR = os.getenv("REPOS_STORAGE_DIR", "./storage/repositories")
_STORAGE_PATH = Path(_RAW_STORAGE_DIR)
if not _STORAGE_PATH.is_absolute():
    _STORAGE_PATH = _BACKEND_DIR / _STORAGE_PATH
REPOS_STORAGE_DIR = _STORAGE_PATH.resolve()

MAX_REPO_SIZE_MB = int(os.getenv("MAX_REPO_SIZE_MB", "100"))
if MAX_REPO_SIZE_MB <= 0:
    raise RuntimeError("MAX_REPO_SIZE_MB must be a positive integer")
MAX_REPO_SIZE_BYTES = MAX_REPO_SIZE_MB * 1024 * 1024

GIT_CLONE_TIMEOUT_SECONDS = int(os.getenv("GIT_CLONE_TIMEOUT_SECONDS", "60"))
if GIT_CLONE_TIMEOUT_SECONDS <= 0:
    raise RuntimeError("GIT_CLONE_TIMEOUT_SECONDS must be a positive integer")

_OWNER_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


class InvalidGitHubURLError(ValueError):
    """Raised when a submitted repository URL is not a valid GitHub repository URL."""


class GitCloneError(RuntimeError):
    """Raised when cloning a repository fails or times out."""


class RepositoryTooLargeError(RuntimeError):
    """Raised when a cloned repository exceeds MAX_REPO_SIZE_MB."""


@dataclass(frozen=True)
class GitHubRepoInfo:
    owner: str
    name: str
    canonical_url: str


@dataclass(frozen=True)
class ClonedRepoResult:
    local_path: str
    latest_commit_sha: str


@dataclass(frozen=True)
class CommitDiffChanges:
    added: list[str]
    modified: list[str]
    deleted: list[str]
    requires_full_scan: bool = False


def parse_github_url(url: str) -> GitHubRepoInfo:
    """Validate a public GitHub HTTPS URL and extract owner, name, and canonical URL."""
    cleaned = url.strip()
    if not cleaned:
        raise InvalidGitHubURLError("GitHub repository URL is required")

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise InvalidGitHubURLError("Only HTTPS GitHub repository URLs are allowed")

    if parsed.username or parsed.password:
        raise InvalidGitHubURLError("Credentials are not allowed in repository URLs")

    hostname = (parsed.hostname or "").lower()
    if hostname not in {"github.com", "www.github.com"} or parsed.port is not None:
        raise InvalidGitHubURLError("Repository URL must belong to github.com")

    if parsed.query or parsed.fragment:
        raise InvalidGitHubURLError(
            "Repository URL must not contain query parameters or fragments"
        )

    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) != 2:
        raise InvalidGitHubURLError(
            "URL must match https://github.com/<owner>/<repository>"
        )

    owner, repo_name = segments
    if repo_name.endswith(".git"):
        repo_name = repo_name[:-4]

    if not _OWNER_PATTERN.match(owner):
        raise InvalidGitHubURLError("Invalid GitHub repository owner")

    if not repo_name or repo_name in {".", ".."} or not _REPO_PATTERN.match(repo_name):
        raise InvalidGitHubURLError("Invalid GitHub repository name")

    canonical_url = f"https://github.com/{owner}/{repo_name}"
    return GitHubRepoInfo(owner=owner, name=repo_name, canonical_url=canonical_url)


def get_repository_dir(user_id: uuid.UUID, repo_id: uuid.UUID) -> Path:
    """Build and verify a safe local directory path scoped to user and repository UUIDs."""
    user_root = (REPOS_STORAGE_DIR / str(user_id)).resolve()
    target_dir = (user_root / str(repo_id)).resolve()
    if not target_dir.is_relative_to(user_root) or target_dir == user_root:
        raise ValueError("Invalid repository storage path")
    return target_dir


def _handle_remove_readonly(func, path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def delete_repository_directory(local_path: str | None, user_id: uuid.UUID) -> None:
    """Safely remove a cloned repository directory belonging to the given user."""
    if not local_path:
        return

    user_root = (REPOS_STORAGE_DIR / str(user_id)).resolve()
    target_dir = Path(local_path).resolve()

    if not target_dir.is_relative_to(user_root) or target_dir == user_root:
        raise ValueError("Refusing to delete path outside user repository storage")

    if target_dir.exists():
        shutil.rmtree(target_dir, onexc=_handle_remove_readonly)


def _get_directory_size_bytes(directory: Path) -> int:
    total_size = 0
    for root, _dirs, files in os.walk(directory, followlinks=False):
        root_path = Path(root)
        for filename in files:
            file_path = root_path / filename
            if not file_path.is_symlink():
                total_size += file_path.stat().st_size
    return total_size


def _run_git_with_timeout(proc, timeout_seconds: int, error_message: str) -> None:
    try:
        _stdout, stderr = proc.proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        proc.proc.kill()
        proc.proc.communicate()
        raise GitCloneError(error_message) from exc

    if proc.proc.returncode != 0:
        raise GitCommandError(proc.args, proc.proc.returncode, stderr=stderr)


def clone_repository(
    canonical_url: str, user_id: uuid.UUID, repo_id: uuid.UUID
) -> ClonedRepoResult:
    """Clone a public GitHub repository into isolated local storage with size and time limits."""
    # Re-validate URL at service boundary so callers cannot bypass URL restrictions.
    repo_info = parse_github_url(canonical_url)
    target_dir = get_repository_dir(user_id, repo_id)

    if target_dir.exists():
        raise GitCloneError("Target repository directory already exists")

    target_dir.parent.mkdir(parents=True, exist_ok=True)
    git_env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
    }

    try:
        proc = Git().clone(
            "--config",
            "core.symlinks=false",
            "--",
            repo_info.canonical_url,
            str(target_dir),
            depth=1,
            env=git_env,
            as_process=True,
        )
        _run_git_with_timeout(
            proc,
            GIT_CLONE_TIMEOUT_SECONDS,
            f"Repository clone timed out after {GIT_CLONE_TIMEOUT_SECONDS} seconds",
        )

        size_bytes = _get_directory_size_bytes(target_dir)
        if size_bytes > MAX_REPO_SIZE_BYTES:
            delete_repository_directory(str(target_dir), user_id)
            raise RepositoryTooLargeError(
                f"Repository exceeds the {MAX_REPO_SIZE_MB} MB size limit"
            )

        repo = Repo(target_dir)
        try:
            latest_commit_sha = repo.head.commit.hexsha
        finally:
            repo.close()

        return ClonedRepoResult(
            local_path=str(target_dir),
            latest_commit_sha=latest_commit_sha,
        )
    except RepositoryTooLargeError:
        raise
    except GitCloneError:
        delete_repository_directory(str(target_dir), user_id)
        raise
    except GitCommandError as exc:
        delete_repository_directory(str(target_dir), user_id)
        raise GitCloneError(
            "Failed to clone public GitHub repository. Verify the URL exists and is public."
        ) from exc
    except Exception as exc:
        delete_repository_directory(str(target_dir), user_id)
        raise GitCloneError("Unexpected error while cloning repository") from exc


def fetch_latest_commit(local_path: str | Path) -> str | None:
    """Fetch remote updates (when origin is configured) and return current HEAD SHA."""
    repo_dir = Path(local_path)
    if not (repo_dir / ".git").exists():
        return None

    git_env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
    }

    repo = Repo(repo_dir)
    try:
        origin = next((r for r in repo.remotes if r.name == "origin"), None)
        if origin is not None:
            parse_github_url(origin.url)
            proc = repo.git.fetch("origin", env=git_env, as_process=True)
            _run_git_with_timeout(
                proc,
                GIT_CLONE_TIMEOUT_SECONDS,
                f"Repository fetch timed out after {GIT_CLONE_TIMEOUT_SECONDS} seconds",
            )

            target_ref = "FETCH_HEAD"
            if not repo.head.is_detached:
                tracking = repo.active_branch.tracking_branch()
                if tracking is not None:
                    target_ref = tracking.name
            repo.git.reset("--hard", target_ref)

            size_bytes = _get_directory_size_bytes(repo_dir)
            if size_bytes > MAX_REPO_SIZE_BYTES:
                raise RepositoryTooLargeError(
                    f"Repository exceeds the {MAX_REPO_SIZE_MB} MB size limit"
                )

        return repo.head.commit.hexsha
    except (RepositoryTooLargeError, GitCloneError, InvalidGitHubURLError):
        raise
    except GitCommandError as exc:
        raise GitCloneError(
            "Failed to fetch latest commits from GitHub repository."
        ) from exc
    finally:
        repo.close()


def get_commit_diff_changes(
    local_path: str | Path, previous_sha: str, latest_sha: str
) -> CommitDiffChanges:
    """Compare two commits and classify added, modified, renamed, and deleted files."""
    if previous_sha == latest_sha:
        return CommitDiffChanges(
            added=[], modified=[], deleted=[], requires_full_scan=False
        )

    repo = Repo(local_path)
    try:
        try:
            repo.commit(previous_sha)
            repo.commit(latest_sha)
        except (BadName, ValueError):
            return CommitDiffChanges(
                added=[], modified=[], deleted=[], requires_full_scan=True
            )

        raw = repo.git.diff("--name-status", "-M", "-z", previous_sha, latest_sha)
        if not raw:
            return CommitDiffChanges(
                added=[], modified=[], deleted=[], requires_full_scan=False
            )

        parts = [p for p in raw.split("\x00") if p != ""]
        added: list[str] = []
        modified: list[str] = []
        deleted: list[str] = []

        idx = 0
        while idx < len(parts):
            status_token = parts[idx]
            code = status_token[0]
            if code in {"R", "C"} and idx + 2 < len(parts):
                old_path = parts[idx + 1]
                new_path = parts[idx + 2]
                idx += 3
                if code == "R":
                    deleted.append(old_path)
                added.append(new_path)
            elif idx + 1 < len(parts):
                path = parts[idx + 1]
                idx += 2
                if code == "A":
                    added.append(path)
                elif code in {"M", "T"}:
                    modified.append(path)
                elif code == "D":
                    deleted.append(path)
            else:
                break

        return CommitDiffChanges(
            added=added,
            modified=modified,
            deleted=deleted,
            requires_full_scan=False,
        )
    finally:
        repo.close()
