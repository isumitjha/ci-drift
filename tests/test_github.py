import json
import os
import stat
import subprocess
import sys
from datetime import UTC, date, datetime

import pytest
from conftest import RESPONSES, FakeApi

from ci_drift import github
from ci_drift.cli import main
from ci_drift.github import ApiError, Cache, Run, gh_api, list_runs, pages, run_jobs

REPO = "octo-org/octo-repo"
TODAY = date(2026, 12, 2)
RUNS = f"repos/{REPO}/actions/runs"


def report(api, *args):
    return main([REPO, "--weeks", "3", *args], api=api, today=TODAY)


def run(run_id=30004, attempt=1):
    return Run(
        run_id, attempt, "CI", ".github/workflows/ci.yml", datetime(2026, 11, 30, tzinfo=UTC)
    )


# gh itself


def test_gh_is_run_with_an_argument_list_and_without_tty_settings(gh, monkeypatch):
    options = []
    run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: options.append(kw) or run(*a, **kw))
    monkeypatch.setenv("GH_FORCE_TTY", "1")
    monkeypatch.setenv("CLICOLOR_FORCE", "1")
    monkeypatch.setenv("GH_HOST", "github.example.com")
    endpoint = f"repos/{REPO}/actions/runs?branch=a%3Bb&per_page=100"
    assert gh_api(endpoint)["total_count"] == 7
    [call] = gh()
    assert call["args"] == ["api", "--method", "GET", endpoint]
    assert options[0]["stdin"] == subprocess.DEVNULL
    assert options[0]["timeout"] == 60
    assert "shell" not in options[0]
    assert "GH_FORCE_TTY" not in call["env"] and "CLICOLOR_FORCE" not in call["env"]
    assert call["env"]["GH_HOST"] == "github.example.com"  # gh's own settings still apply


def test_the_whole_report_through_gh(gh, capsys):
    assert main([REPO, "--weeks", "3"], today=TODAY) == 1
    assert "! +1m53s (+63%)" in capsys.readouterr().out
    assert [call["args"][-1].partition("?")[0] for call in gh()][:2] == [f"repos/{REPO}", RUNS]


def test_gh_missing_exits_two(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main([REPO], today=TODAY) == 2
    assert capsys.readouterr().err == (
        "ci-drift: gh was not found on PATH; install the GitHub CLI from https://cli.github.com\n"
    )


def test_gh_is_never_run_from_a_relative_path_entry(tmp_path, monkeypatch):
    planted = tmp_path / "gh"
    planted.write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\n")
    planted.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(tmp_path / "empty")]))
    with pytest.raises(ApiError, match="gh was not found"):
        gh_api(f"repos/{REPO}")
    assert not (tmp_path / "ran").exists()


def test_relative_entries_are_dropped_from_the_path_gh_gets(gh, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join([".", os.environ["PATH"], "bin"]))
    gh_api(f"repos/{REPO}")
    assert gh()[0]["env"]["PATH"] == str(tmp_path / "bin")


def test_gh_not_signed_in(gh, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_GH_EXIT", "4")
    monkeypatch.setenv(
        "FAKE_GH_STDERR", "To get started with GitHub CLI, please run:  gh auth login\n"
    )
    assert main([REPO], today=TODAY) == 2
    assert capsys.readouterr().err == "ci-drift: gh is not signed in; run `gh auth login` first\n"


def test_gh_errors_show_its_last_line_without_escape_codes(gh, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_GH_EXIT", "1")
    monkeypatch.setenv("FAKE_GH_STDERR", "{}\n\x1b[31mgh: API rate limit exceeded (HTTP 403)\n")
    assert main([REPO, "--branch", "main"], today=TODAY) == 2
    assert capsys.readouterr().err == (
        f"ci-drift: gh api {RUNS} failed: ?[31mgh: API rate limit exceeded (HTTP 403)\n"
    )
    monkeypatch.setenv("FAKE_GH_STDERR", "")
    with pytest.raises(ApiError, match="failed: exit status 1$"):
        gh_api(f"repos/{REPO}")


def test_gh_that_does_not_answer_in_time(gh, monkeypatch):
    monkeypatch.setattr(github, "TIMEOUT", 0.5)
    monkeypatch.setenv("FAKE_GH_SLEEP", "10")
    with pytest.raises(ApiError, match="did not answer within 0.5 seconds"):
        gh_api(f"repos/{REPO}")


def test_gh_output_that_is_not_json(gh, monkeypatch):
    monkeypatch.setenv("FAKE_GH_STDOUT", "\x1b[1;38m{\x1b[m")
    with pytest.raises(ApiError, match=f"gh api repos/{REPO} did not return JSON"):
        gh_api(f"repos/{REPO}?x=1")


# Pagination


def numbered_runs(count, start=1):
    return [
        {
            "id": n,
            "name": "CI",
            "path": ".github/workflows/ci.yml",
            "conclusion": "success",
            "run_attempt": 1,
            "run_started_at": "2026-12-01T10:00:00Z",
        }
        for n in range(start, start + count)
    ]


def paged(items, key, total=None):
    def answer(params):
        page, size = int(params["page"]), int(params["per_page"])
        batch = items[(page - 1) * size : page * size]
        return {"total_count": len(items) if total is None else total, key: batch}

    return answer


def test_runs_and_jobs_are_read_page_by_page():
    api = FakeApi({RUNS: paged(numbered_runs(150), "workflow_runs")})
    runs, complete = list_runs(api, REPO, None, "main", TODAY)
    assert complete and [r.id for r in runs] == list(range(1, 151))
    assert [call.rpartition("page=")[2] for call in api.calls] == ["1", "2"]
    jobs = [
        {"name": f"shard {n}", "status": "completed", "conclusion": "success"} for n in range(120)
    ]
    api.responses[f"{RUNS}/7/jobs"] = paged(jobs, "jobs")
    found, finished = run_jobs(api, REPO, runs[6])
    assert finished and [job["name"] for job in found] == [f"shard {n}" for n in range(120)]


def test_a_full_last_page_stops_at_the_total():
    api = FakeApi({RUNS: paged(numbered_runs(200), "workflow_runs")})
    assert len(list_runs(api, REPO, None, "main", TODAY)[0]) == 200
    assert len(api.calls) == 2


def test_the_run_list_is_cut_off_after_ten_pages(capsys):
    api = FakeApi({f"repos/{REPO}": {"default_branch": "main"}})
    api.responses[RUNS] = paged(numbered_runs(1100), "workflow_runs", total=4000)
    for n in range(1, 1101):
        api.responses[f"{RUNS}/{n}/jobs"] = {"total_count": 0, "jobs": []}
    assert report(api) == 0
    assert len([call for call in api.calls if call.startswith(f"{RUNS}?")]) == 10
    err = capsys.readouterr().err
    assert "GitHub lists at most 1000 runs, so older ones are left out" in err
    assert "Fetching the jobs of 1000 runs" in err


def test_a_run_listed_on_two_pages_counts_once():
    runs = numbered_runs(100)
    pages_seen = {"1": runs, "2": [runs[-1], *numbered_runs(5, start=101)]}
    api = FakeApi(
        {RUNS: lambda params: {"total_count": 106, "workflow_runs": pages_seen[params["page"]]}}
    )
    assert [r.id for r in list_runs(api, REPO, None, "main", TODAY)[0]] == list(range(1, 106))


def test_runs_that_cannot_be_cached_safely_are_skipped():
    good = numbered_runs(1)[0]
    weird = [
        good | {"id": "../../x"},
        good | {"id": 5, "run_attempt": "1/../.."},
        good | {"id": -1},
        good | {"id": 6, "run_attempt": 0},
        good | {"id": 7, "run_started_at": "yesterday"},
        good | {"id": 8, "conclusion": "failure"},
        "not a run",
    ]
    api = FakeApi({RUNS: {"total_count": 8, "workflow_runs": [*weird, good]}})
    assert [r.id for r in list_runs(api, REPO, None, "main", TODAY)[0]] == [1]


def test_pull_requests_from_forks_are_left_out():
    own = numbered_runs(1)[0] | {"repository": {"full_name": REPO}}
    runs = [
        own | {"id": 2, "head_repository": {"full_name": "someone/octo-repo"}},
        own | {"id": 3, "head_repository": {"full_name": REPO}},
        numbered_runs(1, start=4)[0],  # without repository fields: kept
    ]
    api = FakeApi({RUNS: {"total_count": 3, "workflow_runs": runs}})
    assert [r.id for r in list_runs(api, REPO, None, "main", TODAY)[0]] == [3, 4]


def test_pages_rejects_an_answer_without_the_list():
    with pytest.raises(ApiError, match="returned no jobs list"):
        pages(FakeApi({"x": {"jobs": None}}), "x", {}, "jobs")


# Cache


def cached_files(cache):
    return sorted(path.name for path in (cache / "octo-org" / "octo-repo").iterdir())


def test_the_cache_is_private_and_holds_one_file_per_run_attempt(api, cache):
    report(api)
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700
    assert cached_files(cache) == [f"{n}-1.json" for n in range(30000, 30005)] + ["30005-2.json"]
    data = json.loads((cache / "octo-org" / "octo-repo" / "30004-1.json").read_text())
    assert data["version"] == 2
    assert [job["name"] for job in data["jobs"]] == ["lint", "test (ubuntu-latest)", "docs"]
    assert set(data["jobs"][1]) == {"name", "conclusion", "created_at", "started_at", "steps"}
    assert set(data["jobs"][1]["steps"][0]) == {
        "name",
        "number",
        "conclusion",
        "started_at",
        "completed_at",
    }


def test_a_cache_hit_asks_the_api_for_nothing_but_the_run_list(api, capsys):
    report(api)
    first = capsys.readouterr()
    api.calls.clear()
    assert report(api) == 1
    second = capsys.readouterr()
    assert api.paths() == [f"repos/{REPO}", RUNS]
    assert second.out == first.out and second.err == ""


def test_a_new_attempt_of_a_cached_run_is_fetched_again(api, cache, capsys):
    report(api)
    rerun = next(item for item in api.responses[RUNS]["workflow_runs"] if item["id"] == 30004)
    rerun["run_attempt"] = 2
    api.calls.clear()
    report(api)
    assert api.paths()[2:] == [f"{RUNS}/30004/jobs"]
    assert "30004-2.json" in cached_files(cache)


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"\xff\xfe\x00",
        b'"a string"',
        b'{"version": 0, "jobs": []}',
        b'{"version": 1, "jobs": {"lint": 1}}',
        b"",
    ],
)
def test_a_corrupt_cache_file_is_fetched_again_and_replaced(api, cache, content, capsys):
    report(api)
    path = cache / "octo-org" / "octo-repo" / "30004-1.json"
    expected = path.read_text()
    path.write_bytes(content)
    api.calls.clear()
    assert report(api) == 1
    assert api.paths()[2:] == [f"{RUNS}/30004/jobs"]
    assert path.read_text() == expected


def test_cached_entries_of_the_wrong_shape_are_skipped(api, cache, capsys):
    report(api)
    path = cache / "octo-org" / "octo-repo" / "30004-1.json"
    path.write_text(json.dumps({"version": 2, "jobs": [7, {"name": 3}, {"name": "x", "steps": 5}]}))
    expected = {"name": "x", "conclusion": None, "created_at": None, "started_at": None}
    assert Cache(REPO).read(run()) == [expected | {"steps": []}]


def test_a_cache_file_from_version_0_1_0_is_fetched_again(api, cache, capsys):
    report(api)
    path = cache / "octo-org" / "octo-repo" / "30004-1.json"
    old = json.loads(path.read_text())
    for job in old["jobs"]:
        del job["created_at"], job["started_at"]
    path.write_text(json.dumps(old | {"version": 1}))
    api.calls.clear()
    report(api, "--queue")
    assert api.paths()[2:] == [f"{RUNS}/30004/jobs"]
    assert json.loads(path.read_text())["version"] == 2


def test_no_cache_reads_and_writes_nothing(api, cache, capsys):
    report(api)
    api.calls.clear()
    (cache / "octo-org" / "octo-repo" / "30004-1.json").write_text("{}")
    report(api, "--no-cache")
    assert len(api.calls) == 8
    assert (cache / "octo-org" / "octo-repo" / "30004-1.json").read_text() == "{}"


def test_a_deeply_nested_cache_file_is_fetched_again(api, cache, capsys):
    report(api)
    path = cache / "octo-org" / "octo-repo" / "30004-1.json"
    path.write_text("[" * 200_000 + "]" * 200_000)
    api.calls.clear()
    assert report(api) == 1
    assert api.paths()[2:] == [f"{RUNS}/30004/jobs"]


def test_no_cache_creates_no_folder(api, cache, capsys):
    report(api, "--no-cache")
    assert not cache.exists()


@pytest.mark.parametrize("mode", [0o777, 0o770, 0o720])
def test_a_cache_folder_others_can_change_is_not_used(api, cache, capsys, mode):
    cache.mkdir(parents=True)
    cache.chmod(mode)
    assert report(api) == 1
    assert capsys.readouterr().err == (
        f"ci-drift: not using the cache: other users can change {cache}\n"
        "Fetching the jobs of 6 runs...\n"
    )
    assert list(cache.iterdir()) == []


def test_a_cache_folder_only_others_can_read_is_used(api, cache, capsys):
    cache.mkdir(parents=True)
    cache.chmod(0o755)
    report(api)
    assert "30004-1.json" in cached_files(cache)


def test_the_cache_folder_is_named_in_lower_case(cache):
    assert (
        Cache("Octo-Org/Octo-Repo").path(run()) == cache / "octo-org" / "octo-repo" / "30004-1.json"
    )


def test_a_symlinked_cache_folder_is_checked_and_used_at_its_target(tmp_path, cache):
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    cache.parent.mkdir(parents=True)
    cache.symlink_to(target)
    assert Cache(REPO).folder == target / "octo-org" / "octo-repo"
    target.chmod(0o777)
    with pytest.raises(OSError, match=f"other users can change {target}$"):
        Cache(REPO)


def test_a_cache_folder_of_another_user_is_not_used(api, cache, capsys, monkeypatch):
    cache.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(github.os, "getuid", lambda: os.stat(cache).st_uid + 1)
    assert report(api) == 1
    assert capsys.readouterr().err.startswith(
        f"ci-drift: not using the cache: other users can change {cache}\n"
    )
    assert list(cache.iterdir()) == []


def test_a_closed_pipe_ends_quietly(gh, tmp_path):
    script = (
        "import sys; from datetime import date; from ci_drift.cli import main; "
        "sys.exit(main(['octo-org/octo-repo', '--weeks', '3'], today=date(2026, 12, 2)))"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert child.stdout
    child.stdout.close()  # like `| head -0`: nothing reads the report
    _, err = child.communicate(timeout=60)
    assert child.returncode == 2
    assert err.decode() == "Fetching the jobs of 6 runs...\n"


def test_a_cache_that_cannot_be_written_is_skipped_with_a_warning(api, cache, capsys):
    cache.mkdir(parents=True)
    (cache / "octo-org").write_text("a file where the folder should be")
    assert report(api) == 1
    err = capsys.readouterr().err
    assert err.startswith("Fetching the jobs of 6 runs...\nci-drift: not using the cache: ")
    assert err.count("not using the cache") == 1
    assert len(api.calls) == 8


def test_a_job_list_cut_off_after_ten_pages_is_not_cached(api, cache, capsys):
    jobs = [
        {"name": f"shard {n}", "status": "completed", "conclusion": "success"} for n in range(1100)
    ]
    api.responses[f"{RUNS}/30005/jobs"] = paged(jobs, "jobs")
    report(api)
    assert "30005-2.json" not in cached_files(cache)
    assert "30004-1.json" in cached_files(cache)


def test_runs_whose_jobs_are_still_running_are_not_cached(api, cache, capsys):
    api.responses[f"{RUNS}/30005/jobs"]["jobs"][1]["status"] = "in_progress"
    report(api)
    assert "30005-2.json" not in cached_files(cache)


def test_cache_location(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")
    monkeypatch.setenv("HOME", str(tmp_path))
    expected = "Library/Caches" if sys.platform == "darwin" else ".cache"
    assert github.cache_home() == tmp_path / expected / "ci-drift"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert github.cache_home() == tmp_path / "xdg" / "ci-drift"


def test_recorded_fixture_is_the_shape_the_api_returns():
    runs = RESPONSES[RUNS]["workflow_runs"]
    assert {"id", "run_attempt", "run_started_at", "path", "conclusion"} <= set(runs[0])
    jobs = RESPONSES[f"{RUNS}/30005/jobs"]["jobs"]
    assert [(job["name"], job["run_attempt"]) for job in jobs] == [
        ("lint", 1),
        ("test (ubuntu-latest)", 2),
        ("docs", 2),
    ]
