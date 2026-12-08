import copy
import json
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version

import pytest
from conftest import RESPONSES, FakeApi

from ci_drift.cli import duration, main, percentile, printable, week_of, window

REPO = "octo-org/octo-repo"
TODAY = date(2026, 12, 2)  # a Wednesday in 2026-W49; the fixture's runs span 2026-W47 to W49


def report(api, *args, today=TODAY):
    return main([REPO, *args], api=api, today=today)


def step(name, seconds, number=1):
    start = datetime(2026, 11, 17, 10, tzinfo=UTC)
    return {
        "name": name,
        "status": "completed",
        "conclusion": "success",
        "number": number,
        "started_at": start.isoformat(),
        "completed_at": (start + timedelta(seconds=seconds)).isoformat(),
    }


def synthetic(runs, workflow=("CI", ".github/workflows/ci.yml")):
    """API responses for runs given as (day the run started, {step name: seconds}), newest
    first, each with one job named build."""
    data = {f"repos/{REPO}": {"default_branch": "main"}}
    items = []
    for run_id, (day, steps) in enumerate(runs, start=100):
        name, path = workflow
        items.append(
            {
                "id": run_id,
                "name": name,
                "path": path,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
                "run_started_at": f"{day}T10:00:00Z",
            }
        )
        job = {
            "name": "build",
            "status": "completed",
            "conclusion": "success",
            "steps": [step(name, secs, n) for n, (name, secs) in enumerate(steps.items(), 1)],
        }
        data[f"repos/{REPO}/actions/runs/{run_id}/jobs"] = {"total_count": 1, "jobs": [job]}
    data[f"repos/{REPO}/actions/runs"] = {"total_count": len(items), "workflow_runs": items}
    data[f"repos/{REPO}/actions/workflows/ci.yml/runs"] = data[f"repos/{REPO}/actions/runs"]
    return data


def weekly(baseline, latest):
    """Two runs a week for three weeks: `baseline` seconds in the first two, `latest` in W49."""
    days = ["2026-12-01", "2026-11-30", "2026-11-25", "2026-11-24", "2026-11-18", "2026-11-17"]
    return synthetic(
        [(day, {"Run tests": latest if day > "2026-11-29" else baseline}) for day in days]
    )


def as_json(api, capsys, *args, today=TODAY):
    code = report(api, "--json", *args, today=today)
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("values", "p50", "p95"),
    [
        ([10, 20, 30, 40], 25, 38.5),  # p95: rank 3 * 0.95 = 2.85, so 30 + 0.85 * 10
        ([40, 10, 30, 20], 25, 38.5),
        ([7], 7, 7),
        ([1, 2, 3, 4, 5], 3, 4.8),  # p95: rank 3.8, so 4 + 0.8 * 1
        ([0, 100], 50, 95),
        ([5, 5, 5, 60], 5, 51.75),  # p95: rank 2.85, so 5 + 0.85 * 55
    ],
)
def test_percentiles_interpolate_between_ranks(values, p50, p95):
    assert percentile(values, 0.5) == pytest.approx(p50)
    assert percentile(values, 0.95) == pytest.approx(p95)


@pytest.mark.parametrize(
    ("day", "week"),
    [
        (date(2026, 12, 31), "2026-W53"),  # 2026 has 53 ISO weeks
        (date(2027, 1, 3), "2026-W53"),  # a Sunday in January that still belongs to 2026
        (date(2027, 1, 4), "2027-W01"),
        (date(2024, 12, 30), "2025-W01"),  # a Monday in December that belongs to 2025
        (date(2026, 12, 2), "2026-W49"),
    ],
)
def test_weeks_are_iso_weeks(day, week):
    assert week_of(day) == week


def test_window_starts_on_a_monday_and_can_cross_the_year():
    assert window(date(2027, 1, 6), 3) == (date(2026, 12, 21), ["2026-W52", "2026-W53", "2027-W01"])
    assert window(date(2027, 1, 4), 2) == (date(2026, 12, 28), ["2026-W53", "2027-W01"])
    assert window(date(2026, 12, 6), 2) == (date(2026, 11, 23), ["2026-W48", "2026-W49"])


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "0s"), (59.4, "59s"), (59.5, "1m00s"), (184.5, "3m05s"), (3600, "1h00m"), (3725, "1h02m")],
)
def test_durations(seconds, text):
    assert duration(seconds) == text


def test_report_shows_each_step_by_week_and_flags_the_slower_one(api, capsys):
    assert report(api, "--weeks", "3") == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "octo-org/octo-repo, main: 6 successful runs since 2026-11-16",
        "",
        "CI (.github/workflows/ci.yml)",
        "                                                       2026-W47       2026-W48       2026-W49",
        "  runs                                                        2              2              2",
        "  job / step                                         p50    p95     p50    p95     p50    p95",
        "  lint / Set up job                                   2s     2s      2s     2s      2s     2s",
        "  lint / Run actions/checkout@v6                      1s     1s      1s     1s      1s     1s",
        "  lint / Run ruff                                    12s    12s     12s    12s     12s    12s",
        "  lint / Complete job                                 0s     0s      0s     0s      0s     0s",
        "  test (ubuntu-latest) / Set up job                   3s     3s      3s     3s      3s     3s",
        "  test (ubuntu-latest) / Run actions/checkout@v6      2s     2s      2s     2s      2s     2s",
        (
            "  test (ubuntu-latest) / Run tests                 2m55s  3m00s   3m00s  3m05s   4m50s  4m59s"
            "  ! +1m53s (+63%)"
        ),
        "  test (ubuntu-latest) / Upload coverage             20s    22s     21s    21s       -      -",
        "  test (ubuntu-latest) / Check links                 10s    10s     10s    10s     11s    11s",
        "  test (ubuntu-latest) / Smoke test                  31s    31s     30s    30s     30s    31s",
        "  test (ubuntu-latest) / Complete job                 1s     1s      1s     1s      1s     1s",
        "",
        "1 step got slower in the latest week (p50 at least 20% and 30s above the weeks before).",
    ]
    assert captured.err == "Fetching the jobs of 6 runs...\n"
    assert api.paths() == [
        f"repos/{REPO}",
        f"repos/{REPO}/actions/runs",
        *(f"repos/{REPO}/actions/runs/{run_id}/jobs" for run_id in range(30005, 29999, -1)),
    ]


def test_runs_are_listed_once_per_page_with_their_filters(api):
    report(api, "--weeks", "3", "--branch", "release/1.x")
    assert api.calls[0] == (
        f"repos/{REPO}/actions/runs?branch=release%2F1.x&status=success"
        "&created=%3E%3D2026-11-16&exclude_pull_requests=true&per_page=100&page=1"
    )
    assert api.calls[1] == f"repos/{REPO}/actions/runs/30005/jobs?filter=latest&per_page=100&page=1"


def test_json_has_every_week_of_every_step(api, capsys):
    code, data = as_json(api, capsys, "--weeks", "3")
    assert code == 1
    assert {key: data[key] for key in ("repository", "workflow", "branch", "weeks")} == {
        "repository": REPO,
        "workflow": None,
        "branch": "main",
        "weeks": ["2026-W47", "2026-W48", "2026-W49"],
    }
    assert (data["min_percent"], data["min_seconds"]) == (20.0, 30.0)
    [workflow] = data["workflows"]
    assert workflow["name"] == "CI"
    assert workflow["runs"] == {"2026-W47": 2, "2026-W48": 2, "2026-W49": 2}
    tests = next(entry for entry in workflow["steps"] if entry["step"] == "Run tests")
    assert tests == {
        "job": "test (ubuntu-latest)",
        "step": "Run tests",
        "weeks": {
            "2026-W47": {"samples": 2, "p50": 175.0, "p95": 179.5},
            "2026-W48": {"samples": 2, "p50": 180.0, "p95": 184.5},
            "2026-W49": {"samples": 2, "p50": 290.0, "p95": 299.0},
        },
        "regression": {
            "week": "2026-W49",
            "p50": 290.0,
            "baseline_p50": 177.5,
            "increase_seconds": 112.5,
            "increase_percent": 63.4,
        },
    }
    assert [entry["regression"] for entry in workflow["steps"]].count(None) == 10


def test_skipped_cancelled_and_failed_steps_and_jobs_are_left_out(api, capsys):
    _, data = as_json(api, capsys, "--weeks", "3")
    steps = {entry["step"]: entry["weeks"] for entry in data["workflows"][0]["steps"]}
    # Upload coverage was skipped in both W49 runs.
    assert steps["Upload coverage"]["2026-W49"] == {"samples": 0, "p50": None, "p95": None}
    # Check links failed (continue-on-error) in one W49 run, taking 400 seconds.
    assert steps["Check links"]["2026-W49"] == {"samples": 1, "p50": 11.0, "p95": 11.0}
    # Smoke test was cancelled by its timeout in one W48 run, after 600 seconds.
    assert steps["Smoke test"]["2026-W48"] == {"samples": 1, "p50": 30.0, "p95": 30.0}
    # The docs job was skipped every time.
    assert {entry["job"] for entry in data["workflows"][0]["steps"]} == {
        "lint",
        "test (ubuntu-latest)",
    }


def test_successful_steps_of_a_job_that_failed_are_left_out(api, capsys):
    # A job with continue-on-error fails without failing the run.
    api.responses[f"repos/{REPO}/actions/runs/30004/jobs"]["jobs"][0]["conclusion"] = "failure"
    _, data = as_json(api, capsys, "--weeks", "3")
    steps = {
        (entry["job"], entry["step"]): entry["weeks"] for entry in data["workflows"][0]["steps"]
    }
    assert steps[("lint", "Run ruff")]["2026-W49"]["samples"] == 1


def test_steps_without_usable_times_are_left_out(capsys):
    api = FakeApi(weekly(100, 100))
    steps = api.responses[f"repos/{REPO}/actions/runs/100/jobs"]["jobs"][0]["steps"]
    steps += [
        step("Backwards", 30, 2) | {"started_at": "2026-11-17T10:05:00Z"},
        step("Unfinished", 30, 3) | {"completed_at": None},
        step("Garbled", 30, 4) | {"started_at": "soon"},
        step("No zone", 30, 5) | {"started_at": "2026-11-17T10:00:00"},  # read as UTC
    ]
    _, data = as_json(api, capsys, "--weeks", "3")
    found = {entry["step"]: entry["weeks"]["2026-W49"] for entry in data["workflows"][0]["steps"]}
    assert set(found) == {"Run tests", "No zone"}
    assert found["No zone"] == {"samples": 1, "p50": 30.0, "p95": 30.0}


def test_interrupted_exits_130(capsys):
    def interrupted(endpoint):
        raise KeyboardInterrupt

    assert report(interrupted) == 130


def test_an_unexpected_error_exits_two_not_one(capsys):
    def broken(endpoint):
        raise RuntimeError("boom\x1b[2J")

    assert report(broken) == 2
    assert capsys.readouterr().err == "ci-drift: unexpected error: RuntimeError('boom\\x1b[2J')\n"


def test_a_rerun_counts_the_latest_attempt_of_each_job_once(api, capsys):
    jobs = api.responses[f"repos/{REPO}/actions/runs/30005/jobs"]
    first_attempt = copy.deepcopy(jobs["jobs"][1]) | {"id": 300052, "run_attempt": 1}
    first_attempt["steps"][2] |= {"completed_at": "2026-12-01T09:01:52Z"}  # 100 seconds
    # Like the API: filter=latest gives the last attempt of each job, anything else all of them.
    api.responses[f"repos/{REPO}/actions/runs/30005/jobs"] = lambda params: (
        jobs
        if params.get("filter") == "latest"
        else {"total_count": 4, "jobs": [*jobs["jobs"], first_attempt]}
    )
    _, data = as_json(api, capsys, "--weeks", "3")
    steps = {
        (entry["job"], entry["step"]): entry["weeks"] for entry in data["workflows"][0]["steps"]
    }
    # Run 30005 is attempt 2: its test job was re-run, its lint job kept attempt 1.
    assert steps[("lint", "Run ruff")]["2026-W49"]["samples"] == 2
    assert steps[("test (ubuntu-latest)", "Run tests")]["2026-W49"] == {
        "samples": 2,
        "p50": 290.0,
        "p95": 299.0,
    }


def test_no_regression_exits_zero(capsys):
    assert report(FakeApi(weekly(100, 110)), "--weeks", "3") == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "No step got slower in the latest week (p50 at least 20% and 30s above the weeks before)."
    )


@pytest.mark.parametrize(
    ("baseline", "latest", "options", "flagged"),
    [
        (100, 125, [], False),  # +25% but only +25s
        (100, 125, ["--min-seconds", "20"], True),
        (100, 125, ["--min-seconds", "20", "--min-percent", "30"], False),
        (150, 180, [], True),  # exactly +20% and +30s
        (150, 179, [], False),
        (600, 660, [], False),  # +60s but only +10%
        (600, 660, ["--min-percent", "10"], True),
        (100, 100, ["--min-percent", "0", "--min-seconds", "0"], False),  # unchanged
        (100, 90, ["--min-percent", "0", "--min-seconds", "0"], False),  # faster
    ],
)
def test_a_step_is_flagged_only_above_both_thresholds(baseline, latest, options, flagged, capsys):
    code = report(FakeApi(weekly(baseline, latest)), "--weeks", "3", *options)
    assert code == (1 if flagged else 0)
    assert (" ! +" in capsys.readouterr().out) is flagged


def test_a_step_that_took_no_time_before_is_flagged_by_seconds_alone(capsys):
    assert report(FakeApi(weekly(0, 45)), "--weeks", "3") == 1
    out = capsys.readouterr().out
    assert "  ! +45s\n" in out
    _, data = as_json(FakeApi(weekly(0, 45)), capsys, "--weeks", "3")
    assert data["workflows"][0]["steps"][0]["regression"]["increase_percent"] is None


def test_the_latest_week_with_runs_is_compared_when_this_week_has_none(capsys):
    # A Monday morning in W50, before any run: W49 is compared with W47 and W48.
    api = FakeApi(weekly(100, 200))
    assert report(api, "--weeks", "4", today=date(2026, 12, 7)) == 1
    out = capsys.readouterr().out
    assert "2026-W47       2026-W48       2026-W49       2026-W50" in out
    assert "1m40s  1m40s   1m40s  1m40s   3m20s  3m20s       -      -  ! +1m40s (+100%)" in out


def test_one_week_of_runs_has_nothing_to_compare_with(capsys):
    api = FakeApi(synthetic([("2026-12-01", {"Run tests": 500}), ("2026-11-30", {"Run tests": 5})]))
    assert report(api, "--weeks", "3") == 0


def test_steps_are_listed_in_the_order_they_ran_in_the_newest_run(capsys):
    api = FakeApi(
        synthetic([("2026-12-01", {"b": 1, "a": 2, "c": 3}), ("2026-11-24", {"c": 3, "a": 2})])
    )
    _, data = as_json(api, capsys, "--weeks", "3")
    assert [entry["step"] for entry in data["workflows"][0]["steps"]] == ["b", "a", "c"]


def test_each_workflow_gets_its_own_table(capsys):
    api = FakeApi(synthetic([("2026-12-01", {"Build": 60})]))
    other = synthetic(
        [("2026-12-01", {"Deploy": 30})], workflow=("Release", ".github/workflows/release.yml")
    )
    release_run = other[f"repos/{REPO}/actions/runs"]["workflow_runs"][0] | {"id": 200}
    api.responses[f"repos/{REPO}/actions/runs"]["workflow_runs"].append(release_run)
    api.responses[f"repos/{REPO}/actions/runs/200/jobs"] = other[
        f"repos/{REPO}/actions/runs/100/jobs"
    ]
    assert report(api, "--weeks", "2") == 0
    out = capsys.readouterr().out
    assert "\nCI (.github/workflows/ci.yml)\n" in out
    assert "\nRelease (.github/workflows/release.yml)\n" in out
    assert out.index("build / Build") < out.index("Release (") < out.index("build / Deploy")


def test_runs_outside_the_window_are_ignored(capsys):
    api = FakeApi(synthetic([("2026-12-01", {"Run tests": 60}), ("2026-11-01", {"Run tests": 1})]))
    _, data = as_json(api, capsys, "--weeks", "2")
    assert data["workflows"][0]["runs"] == {"2026-W48": 0, "2026-W49": 1}


def test_a_run_after_today_is_ignored(capsys):
    # GitHub's clock can be ahead: a run that started just after midnight UTC on Monday.
    api = FakeApi(weekly(100, 100))
    api.responses[f"repos/{REPO}/actions/runs"]["workflow_runs"][0]["run_started_at"] = (
        "2026-12-07T00:00:05Z"
    )
    _, data = as_json(api, capsys, "--weeks", "3", today=date(2026, 12, 6))
    assert data["workflows"][0]["runs"] == {"2026-W47": 2, "2026-W48": 2, "2026-W49": 1}


def test_no_successful_runs(capsys):
    api = FakeApi(synthetic([]))
    assert report(api, "--branch", "nope", "--workflow", "ci.yml") == 0
    assert (
        capsys.readouterr().out
        == "octo-org/octo-repo, ci.yml on nope: 0 successful runs since 2026-11-09\n"
    )


def test_branch_given_skips_the_default_branch_lookup(api):
    report(api, "--weeks", "3", "--branch", "main")
    assert f"repos/{REPO}" not in api.paths()


def test_workflow_file_selects_its_runs(api):
    assert report(api, "--weeks", "3", "--workflow", ".github/workflows/ci.yml") == 1
    assert api.paths()[1] == f"repos/{REPO}/actions/workflows/ci.yml/runs"


def test_branch_names_cannot_add_parameters_or_gh_placeholders(api):
    report(api, "--branch", "{owner}&status=failure#x y")
    assert api.calls[0].startswith(
        f"repos/{REPO}/actions/runs?branch=%7Bowner%7D%26status%3Dfailure%23x+y&status=success&"
    )


@pytest.mark.parametrize(
    "args",
    [
        ["octo-org"],
        ["octo-org/"],
        ["octo-org/.."],
        ["octo-org/."],
        ["../octo-repo"],
        ["-octo/octo-repo"],
        ["octo-org/octo-repo/extra"],
        ["octo-org/octo repo"],
        ["octo-org/octo-repo?x=1"],
        [REPO, "--workflow", "../../../user.yml"],
        [REPO, "--workflow", "ci.yml/../../x.yml"],
        [REPO, "--workflow", "build.sh"],
        [REPO, "--workflow", "1e3"],
        [REPO, "--weeks", "1"],
        [REPO, "--weeks", "53"],
        [REPO, "--weeks", "two"],
        [REPO, "--min-percent", "-1"],
        [REPO, "--min-seconds", "nan"],
        [REPO, "--min-seconds", "inf"],
    ],
)
def test_invalid_arguments_exit_two_before_any_call(args, api, capsys):
    with pytest.raises(SystemExit) as exc:
        main(args, api=api, today=TODAY)
    assert exc.value.code == 2
    assert api.calls == []


def test_api_errors_exit_two(api, capsys):
    assert report(api, "--workflow", "missing.yml") == 2
    assert capsys.readouterr().err == (
        "ci-drift: gh api repos/octo-org/octo-repo/actions/workflows/missing.yml/runs failed: "
        "gh: Not Found (HTTP 404)\n"
    )


def test_an_unexpected_answer_exits_two(api, capsys):
    api.responses[f"repos/{REPO}/actions/runs"] = {"message": "Moved Permanently"}
    assert report(api) == 2
    assert "returned no workflow_runs list" in capsys.readouterr().err
    api.responses[f"repos/{REPO}"] = ["not", "a", "repository"]
    assert report(api) == 2
    assert "returned no default branch" in capsys.readouterr().err


def test_names_from_the_api_cannot_reach_the_terminal_as_escape_codes(api, capsys):
    hostile = "Run \x1b]0;owned\x07tests\u202e\x9b2J\nnext\x7f"
    for run_id in range(30000, 30006):
        jobs = api.responses[f"repos/{REPO}/actions/runs/{run_id}/jobs"]["jobs"]
        jobs[1]["steps"][2]["name"] = hostile
        jobs[1]["name"] = "test \x1b[2J"
    api.responses[f"repos/{REPO}/actions/runs"]["workflow_runs"][1]["name"] = "CI\x1b[31m"
    api.responses[f"repos/{REPO}"]["default_branch"] = "main\x1b[8m"
    api.responses[f"repos/{REPO}/actions/runs"]["workflow_runs"] = []
    report(api, "--weeks", "3")
    assert capsys.readouterr().out.startswith("octo-org/octo-repo, main?[8m: 0 successful runs")
    api.responses = FakeApi(api.responses).responses | {
        f"repos/{REPO}/actions/runs": RESPONSES[f"repos/{REPO}/actions/runs"]
    }
    api.responses[f"repos/{REPO}/actions/runs"]["workflow_runs"][1]["name"] = "CI\x1b[31m"
    report(api, "--weeks", "3")
    out = capsys.readouterr().out
    assert "\nCI?[31m (.github/workflows/ci.yml)\n" in out
    assert "test ?[2J / Run ?]0;owned?tests??2J?next?" in out
    assert all(char.isprintable() for line in out.splitlines() for char in line)
    report(api, "--weeks", "3", "--json")
    out = capsys.readouterr().out
    assert out.isascii() and all(char.isprintable() for line in out.splitlines() for char in line)
    names = {entry["step"] for entry in json.loads(out)["workflows"][0]["steps"]}
    assert hostile in names


def test_long_step_names_are_cut_in_the_table_but_not_in_json(api, capsys):
    long = "Run " + "x" * 80
    api.responses[f"repos/{REPO}/actions/runs/30005/jobs"]["jobs"][0]["steps"][2]["name"] = long
    report(api, "--weeks", "3")
    assert "  lint / Run " + "x" * 48 + "… " in capsys.readouterr().out
    _, data = as_json(api, capsys, "--weeks", "3")
    assert long in {entry["step"] for entry in data["workflows"][0]["steps"]}


def test_printable_replaces_control_characters():
    assert printable("ok\x1b[0m\t\u200e✓") == "ok?[0m??✓"


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == version("isumitjha-ci-drift")


CELLS = "Each cell is the p50 / p95 of a step's duration in that week (UTC)."


def test_markdown_report(api, capsys):
    assert report(api, "--weeks", "3", "--markdown", "--workflow", "ci.yml") == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[:9] == [
        "### Step durations: `octo-org/octo-repo`, `ci.yml` on `main`",
        "",
        f"6 successful runs since 2026-11-16. {CELLS}",
        "",
        "#### `CI` (`.github/workflows/ci.yml`)",
        "",
        "| Job / step | 2026-W47 | 2026-W48 | 2026-W49 | Change |",
        "| :-- | --: | --: | --: | :-- |",
        "| Runs | 2 | 2 | 2 |  |",
    ]
    assert (
        "| `test (ubuntu-latest) / Run tests` | 2m55s / 3m00s | 3m00s / 3m05s | 4m50s / 4m59s "
        "| **+1m53s (+63%)** |"
    ) in lines
    assert (
        "| `test (ubuntu-latest) / Upload coverage` | 20s / 22s | 21s / 21s | - / - |  |" in lines
    )
    assert lines[-2:] == [
        "",
        "1 step got slower in the latest week (p50 at least 20% and 30s above the weeks before).",
    ]


def test_markdown_names_cannot_format_link_mention_or_split_a_cell(api, capsys):
    name = "Notify @octocat | [docs](https://example.com) ``x`` **now**\x1b[2J"
    api.responses[f"repos/{REPO}/actions/runs/30005/jobs"]["jobs"][0]["steps"][2]["name"] = name
    report(api, "--weeks", "3", "--markdown")
    cell = "```lint / Notify @octocat \\| [docs](https://example.com) ``x`` **now**?[2J```"
    assert f"| {cell} | - / - | - / - | 12s / 12s |  |" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    ("job", "cell"), [("a`b", "``a`b / Set up job``"), ("`edge", "`` `edge / Set up job ``")]
)
def test_markdown_code_spans_get_a_longer_fence(api, capsys, job, cell):
    api.responses[f"repos/{REPO}/actions/runs/30005/jobs"]["jobs"][0]["name"] = job
    report(api, "--weeks", "3", "--markdown")
    assert f"| {cell} | - / - | - / - | 2s / 2s |  |" in capsys.readouterr().out.splitlines()


def test_markdown_escapes_pipes_only_inside_the_table(api, capsys):
    api.responses[f"repos/{REPO}/actions/runs/30005/jobs"]["jobs"][0]["name"] = "a|b"
    report(api, "--weeks", "3", "--markdown", "--branch", "rel|1")
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "### Step durations: `octo-org/octo-repo`, `rel|1`"
    assert "| `a\\|b / Set up job` | - / - | - / - | 2s / 2s |  |" in lines


def test_markdown_without_runs(capsys):
    assert report(FakeApi(synthetic([])), "--markdown", "--branch", "dev") == 0
    assert capsys.readouterr().out.splitlines() == [
        "### Step durations: `octo-org/octo-repo`, `dev`",
        "",
        f"0 successful runs since 2026-11-09. {CELLS}",
    ]


def test_markdown_and_json_cannot_be_combined(api, capsys):
    with pytest.raises(SystemExit) as exc:
        report(api, "--markdown", "--json")
    assert exc.value.code == 2
    assert api.calls == []


def jobs_and_steps(data):
    return {(entry["job"], entry["step"]) for w in data["workflows"] for entry in w["steps"]}


def test_job_limits_the_report_and_the_exit_status_to_that_job(api, capsys):
    assert report(api, "--weeks", "3", "--job", "lint") == 0
    out = capsys.readouterr().out
    assert "  lint / Run ruff " in out and "test (ubuntu-latest)" not in out
    assert out.splitlines()[-1].startswith("No step got slower")
    _, data = as_json(api, capsys, "--weeks", "3", "--job", "lint")
    assert data["jobs"] == ["lint"]
    assert {job for job, _ in jobs_and_steps(data)} == {"lint"}


@pytest.mark.parametrize(
    "names",
    [["test"], ["test (ubuntu-latest)"], ["lint", "test"], ["test", "test (ubuntu-latest)"]],
)
def test_a_matrix_job_is_named_with_or_without_its_values(api, capsys, names):
    options = [option for name in names for option in ("--job", name)]
    code, data = as_json(api, capsys, "--weeks", "3", *options)
    assert code == 1
    expected = {"test (ubuntu-latest)"} | ({"lint"} if "lint" in names else set())
    assert {job for job, _ in jobs_and_steps(data)} == expected


def test_a_job_name_must_match_whole_words(api, capsys):
    assert report(api, "--weeks", "3", "--job", "tes") == 2
    assert capsys.readouterr().err.endswith(
        "ci-drift: --job tes: no job of that name in these runs\n"
    )


def test_an_unknown_job_exits_two(api, capsys):
    assert report(api, "--weeks", "3", "--job", "lint", "--job", "deploy\x1b[2J") == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.endswith("ci-drift: --job deploy?[2J: no job of that name in these runs\n")


def test_a_job_that_never_succeeded_is_known_but_has_nothing_to_show(api, capsys):
    assert report(api, "--weeks", "3", "--job", "docs") == 0
    out = capsys.readouterr().out
    assert "CI (.github/workflows/ci.yml)" not in out
    assert out.splitlines()[-1].startswith("No step got slower")


def test_job_without_runs_is_not_an_error(capsys):
    assert report(FakeApi(synthetic([])), "--job", "deploy") == 0


def test_workflows_without_the_job_are_not_listed(capsys):
    api = FakeApi(synthetic([("2026-12-01", {"Build": 60})]))
    other = synthetic(
        [("2026-12-01", {"Deploy": 30})], workflow=("Release", ".github/workflows/release.yml")
    )
    other_jobs = other[f"repos/{REPO}/actions/runs/100/jobs"]
    other_jobs["jobs"][0]["name"] = "publish"
    api.responses[f"repos/{REPO}/actions/runs"]["workflow_runs"].append(
        other[f"repos/{REPO}/actions/runs"]["workflow_runs"][0] | {"id": 200}
    )
    api.responses[f"repos/{REPO}/actions/runs/200/jobs"] = other_jobs
    report(api, "--weeks", "2", "--job", "publish")
    out = capsys.readouterr().out
    assert "Release (.github/workflows/release.yml)" in out and "CI (" not in out


def wait(api, run_id, seconds, job=1):
    """Make a job of the run wait `seconds` for a runner."""
    found = api.responses[f"repos/{REPO}/actions/runs/{run_id}/jobs"]["jobs"][job]
    started = datetime.fromisoformat(found["started_at"])
    found["created_at"] = (started - timedelta(seconds=seconds)).isoformat()


def test_queue_adds_how_long_each_job_waited_for_a_runner(api, capsys):
    for run_id in (30004, 30005):
        wait(api, run_id, 360)
    assert report(api, "--weeks", "3", "--queue", "--job", "test") == 1
    out = capsys.readouterr().out.splitlines()
    assert out[6:8] == [
        (
            "  test (ubuntu-latest) / (queued)                     4s     4s      4s     4s   6m00s  6m00s"
            "  ! +5m56s (+8900%)"
        ),
        "  test (ubuntu-latest) / Set up job                   3s     3s      3s     3s      3s     3s",
    ]
    assert out[-1] == "2 steps got slower in the latest week " + (
        "(p50 at least 20% and 30s above the weeks before)."
    )


def test_queue_rows_are_null_steps_in_json(api, capsys):
    _, data = as_json(api, capsys, "--weeks", "3", "--queue")
    queued = [entry for entry in data["workflows"][0]["steps"] if entry["step"] is None]
    assert [entry["job"] for entry in queued] == ["lint", "test (ubuntu-latest)"]
    assert queued[0]["weeks"]["2026-W49"] == {"samples": 2, "p50": 4.0, "p95": 4.0}


def test_queue_is_off_by_default(api, capsys):
    for run_id in (30004, 30005):
        wait(api, run_id, 360)
    _, data = as_json(api, capsys, "--weeks", "3", "--job", "lint")
    assert all(entry["step"] is not None for entry in data["workflows"][0]["steps"])
    assert report(api, "--weeks", "3", "--job", "lint") == 0


def test_queue_skips_jobs_without_usable_times(api, capsys):
    jobs = api.responses[f"repos/{REPO}/actions/runs/30005/jobs"]["jobs"]
    jobs[0]["created_at"] = None
    wait(api, 30004, -10, job=0)  # created after it started
    _, data = as_json(api, capsys, "--weeks", "3", "--queue", "--job", "lint")
    [queued] = [entry for entry in data["workflows"][0]["steps"] if entry["step"] is None]
    assert queued["weeks"]["2026-W49"] == {"samples": 0, "p50": None, "p95": None}


def test_queue_in_markdown(api, capsys):
    report(api, "--weeks", "3", "--queue", "--markdown", "--job", "lint")
    assert "| `lint / (queued)` | 4s / 4s | 4s / 4s | 4s / 4s |  |" in capsys.readouterr().out
