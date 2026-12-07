"""Read successful workflow runs and their jobs through `gh api`, with a cache per run attempt."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

Api = Callable[[str], Any]

TIMEOUT = 60  # seconds for each gh call
PER_PAGE = 100
MAX_PAGES = 10  # GitHub returns at most 1,000 runs for a filtered list
CACHE_VERSION = 2  # 2 added the times a job was created and started
# With these set, gh writes colours or starts a pager even when its output is a pipe.
TTY_VARIABLES = ("GH_FORCE_TTY", "CLICOLOR_FORCE")


class ApiError(Exception):
    pass


@dataclass(frozen=True)
class Run:
    id: int
    attempt: int
    workflow: str
    path: str
    started: datetime


def gh_api(endpoint: str) -> Any:
    """GET `endpoint` with `gh api` and return the decoded JSON. gh does the authentication."""
    # Only absolute PATH entries: a relative one such as "." could run a planted gh.
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    path = os.pathsep.join(filter(os.path.isabs, entries))
    gh = shutil.which("gh", path=path)
    if not gh:
        raise ApiError(
            "gh was not found on PATH; install the GitHub CLI from https://cli.github.com"
        )
    env = {key: value for key, value in os.environ.items() if key not in TTY_VARIABLES}
    try:
        result = subprocess.run(
            [gh, "api", "--method", "GET", endpoint],
            env={**env, "PATH": path},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ApiError(f"gh api did not answer within {TIMEOUT} seconds") from exc
    except OSError as exc:
        raise ApiError(f"cannot run gh: {exc.strerror or exc}") from exc
    where = endpoint.partition("?")[0]
    if result.returncode == 4:  # gh's exit status when it has no credentials
        raise ApiError("gh is not signed in; run `gh auth login` first")
    if result.returncode != 0:
        output = result.stderr.strip() or result.stdout.strip()
        reason = output.splitlines()[-1] if output else f"exit status {result.returncode}"
        raise ApiError(f"gh api {where} failed: {reason}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ApiError(f"gh api {where} did not return JSON") from exc


def pages(api: Api, endpoint: str, params: dict[str, str], key: str) -> tuple[list[Any], bool]:
    """Every item under `key`, page by page, and whether that is all of them."""
    items: list[Any] = []
    for page in range(1, MAX_PAGES + 1):
        # urlencode escapes every value, so a branch name can neither add parameters nor
        # contain one of the {owner}/{repo}/{branch} placeholders that gh would fill in.
        data = api(f"{endpoint}?{urlencode({**params, 'per_page': PER_PAGE, 'page': page})}")
        batch = data.get(key) if isinstance(data, dict) else None
        if not isinstance(batch, list):
            raise ApiError(f"gh api {endpoint} returned no {key} list")
        items += batch
        total = data.get("total_count")
        if len(batch) < PER_PAGE or (isinstance(total, int) and len(items) >= total):
            return items, True
    return items, False


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def default_branch(api: Api, repo: str) -> str:
    data = api(f"repos/{repo}")
    branch = data.get("default_branch") if isinstance(data, dict) else None
    if not isinstance(branch, str) or not branch:
        raise ApiError(f"gh api repos/{repo} returned no default branch")
    return branch


def list_runs(
    api: Api, repo: str, workflow: str | None, branch: str, since: date
) -> tuple[list[Run], bool]:
    """Successful runs on `branch` created since `since`, newest first, and whether the API
    listed all of them."""
    endpoint = f"repos/{repo}/actions/" + (f"workflows/{workflow}/runs" if workflow else "runs")
    params = {
        "branch": branch,
        "status": "success",
        "created": f">={since.isoformat()}",
        "exclude_pull_requests": "true",
    }
    items, complete = pages(api, endpoint, params, "workflow_runs")
    runs: dict[int, Run] = {}
    for item in items:
        if not isinstance(item, dict) or item.get("conclusion") != "success":
            continue
        # branch= also matches pull requests from forks whose branch has the same name.
        head, base = item.get("head_repository"), item.get("repository")
        if (
            isinstance(head, dict)
            and isinstance(base, dict)
            and head.get("full_name") != base.get("full_name")
        ):
            continue
        run_id, attempt = item.get("id"), item.get("run_attempt")
        started = timestamp(item.get("run_started_at"))
        # Both numbers end up in a cache file name, so they must be plain positive integers.
        if not (
            isinstance(run_id, int) and run_id > 0 and isinstance(attempt, int) and attempt > 0
        ):
            continue
        if started:  # keyed by id: a run that finished while paging can be listed twice
            path = item.get("path") if isinstance(item.get("path"), str) else ""
            name = item.get("name") if isinstance(item.get("name"), str) else path
            runs[run_id] = Run(run_id, attempt, name, path, started)
    return list(runs.values()), complete


def as_step(item: Any) -> dict | None:
    if not isinstance(item, dict) or not isinstance(item.get("name"), str):
        return None
    number = item.get("number")
    return {
        "name": item["name"],
        "number": number if isinstance(number, int) else 0,
        "conclusion": item.get("conclusion"),
        "started_at": item.get("started_at"),
        "completed_at": item.get("completed_at"),
    }


def as_job(item: Any) -> dict | None:
    """The fields of a job that ci-drift uses, in the form it caches them."""
    if not isinstance(item, dict) or not isinstance(item.get("name"), str):
        return None
    steps = item.get("steps") if isinstance(item.get("steps"), list) else []
    return {
        "name": item["name"],
        "conclusion": item.get("conclusion"),
        "created_at": item.get("created_at"),
        "started_at": item.get("started_at"),
        "steps": [step for entry in steps if (step := as_step(entry))],
    }


def run_jobs(api: Api, repo: str, run: Run) -> tuple[list[dict], bool]:
    """The jobs of a run's latest attempt, and whether all of them had finished."""
    # filter=latest gives the last attempt of each job, so a job that was re-run counts once.
    endpoint = f"repos/{repo}/actions/runs/{run.id}/jobs"
    items, complete = pages(api, endpoint, {"filter": "latest"}, "jobs")
    # A list cut off after the last page must not be cached as if it were all the jobs.
    done = all(isinstance(item, dict) and item.get("status") == "completed" for item in items)
    finished = complete and done
    return [job for item in items if (job := as_job(item))], finished


def cache_home() -> Path:
    base = os.environ.get("XDG_CACHE_HOME", "")
    if os.path.isabs(base):  # the XDG spec says to ignore a relative path
        return Path(base) / "ci-drift"
    return Path.home() / ("Library/Caches" if sys.platform == "darwin" else ".cache") / "ci-drift"


class Cache:
    """The jobs of finished runs, one file per run attempt. A finished attempt never changes;
    a re-run gets a new attempt number and so a new file."""

    def __init__(self, repo: str) -> None:
        root = cache_home()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = root.resolve()  # check and use the same folder, even if the path is a symlink
        info = root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise OSError(f"other users can change {root}")
        # OWNER/REPO was validated, so these are two plain folder names.
        self.folder = root.joinpath(*repo.lower().split("/"))

    def path(self, run: Run) -> Path:
        return self.folder / f"{run.id}-{run.attempt}.json"

    def read(self, run: Run) -> list[dict] | None:
        """The cached jobs, or None when the file is missing, unreadable or from another
        version of ci-drift."""
        try:
            data = json.loads(self.path(run).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
            return None
        jobs = data.get("jobs")
        return [job for item in jobs if (job := as_job(item))] if isinstance(jobs, list) else None

    def write(self, run: Run, jobs: list[dict]) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=self.folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump({"version": CACHE_VERSION, "jobs": jobs}, file)
            os.replace(temp, self.path(run))
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
