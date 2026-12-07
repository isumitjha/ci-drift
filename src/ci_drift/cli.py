"""Show the p50 and p95 duration of every GitHub Actions step, week by week, and flag the steps
that got slower."""

import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version

from ci_drift.github import (
    MAX_PAGES,
    PER_PAGE,
    Api,
    ApiError,
    Cache,
    Run,
    default_branch,
    gh_api,
    list_runs,
    run_jobs,
    timestamp,
)

# GitHub's rules for account and repository names; managed user accounts also use "_".
OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
WORKFLOW = re.compile(r"[0-9]+|[A-Za-z0-9_.-]+\.ya?ml")
LABEL_WIDTH = 60


def printable(text: str) -> str:
    """Replace non-printable characters, so names from the API cannot send escape sequences or
    bidi overrides to the terminal."""
    return "".join(char if char.isprintable() else "?" for char in text)


def warn(text: str) -> None:
    print(f"ci-drift: {printable(text)}", file=sys.stderr, flush=True)


def repository(value: str) -> str:
    owner, _, name = value.partition("/")
    if not (OWNER.fullmatch(owner) and REPO.fullmatch(name) and name not in (".", "..")):
        raise argparse.ArgumentTypeError("must be OWNER/REPO, such as cli/cli")
    return value


def workflow_file(value: str) -> str:
    name = value.removeprefix(".github/workflows/")
    if not WORKFLOW.fullmatch(name):
        raise argparse.ArgumentTypeError("must be a workflow file name such as ci.yml, or its ID")
    return name


def week_count(value: str) -> int:
    try:
        weeks = int(value)
    except ValueError:
        weeks = 0
    if not 2 <= weeks <= 52:
        raise argparse.ArgumentTypeError("must be a whole number from 2 to 52")
    return weeks


def threshold(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = -1.0
    if not (math.isfinite(number) and number >= 0):
        raise argparse.ArgumentTypeError("must be a number, 0 or more")
    return number


def week_of(day: date) -> str:
    """The ISO week of `day`, such as 2026-W53. ISO weeks start on Monday and belong to the
    year that has their Thursday."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def window(today: date, weeks: int) -> tuple[date, list[str]]:
    """The Monday the window starts on, and its weeks; the last one is today's."""
    start = today - timedelta(days=today.weekday(), weeks=weeks - 1)
    return start, [week_of(start + timedelta(weeks=n)) for n in range(weeks)]


def percentile(values: list[float], fraction: float) -> float:
    """Linear interpolation between the two nearest ranks, like numpy's default and
    PERCENTILE.INC in spreadsheets."""
    ordered = sorted(values)
    rank = (len(ordered) - 1) * fraction
    low = math.floor(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def duration(seconds: float) -> str:
    whole = int(seconds + 0.5)  # half up: round() would show 184.5 seconds as 3m04s
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m{whole % 60:02d}s"
    return f"{whole // 3600}h{whole % 3600 // 60:02d}m"


def plural(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


@dataclass
class Step:
    job: str
    name: str
    number: int  # its position in the newest run, to list steps in the order they run
    durations: defaultdict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    regression: dict | None = None


@dataclass
class Workflow:
    name: str
    path: str
    runs: Counter[str] = field(default_factory=Counter)
    steps: dict[tuple[str, str], Step] = field(default_factory=dict)

    def add(self, week: str, jobs: list[dict]) -> None:
        self.runs[week] += 1
        for job in jobs:
            if job["conclusion"] != "success":
                continue
            for step in job["steps"]:
                start, end = timestamp(step["started_at"]), timestamp(step["completed_at"])
                # Skipped steps, and failed ones in a job that went on, are left out.
                if step["conclusion"] != "success" or not start or not end or end < start:
                    continue
                key = (job["name"], step["name"])
                entry = self.steps.setdefault(key, Step(*key, step["number"]))
                entry.durations[week].append((end - start).total_seconds())


def compare(step: Step, weeks: list[str], min_percent: float, min_seconds: float) -> dict | None:
    """The step's p50 in the last of `weeks` against its p50 over all the earlier ones, if it
    grew by at least both thresholds."""
    latest = step.durations.get(weeks[-1])
    earlier = [seconds for week in weeks[:-1] for seconds in step.durations.get(week, [])]
    if not latest or not earlier:
        return None
    p50, baseline = percentile(latest, 0.5), percentile(earlier, 0.5)
    increase = p50 - baseline
    percent = 100 * increase / baseline if baseline else None
    if increase <= 0 or increase < min_seconds or (percent is not None and percent < min_percent):
        return None
    return {
        "week": weeks[-1],
        "p50": round(p50, 1),
        "baseline_p50": round(baseline, 1),
        "increase_seconds": round(increase, 1),
        "increase_percent": None if percent is None else round(percent, 1),
    }


def load_jobs(api: Api, repo: str, runs: list[Run], use_cache: bool) -> dict[int, list[dict]]:
    cache = None
    if use_cache:
        try:
            cache = Cache(repo)
        except OSError as exc:
            warn(f"not using the cache: {exc}")
    jobs: dict[int, list[dict]] = {}
    for run in runs:
        if cache and (cached := cache.read(run)) is not None:
            jobs[run.id] = cached
    missing = [run for run in runs if run.id not in jobs]
    if missing:
        print(f"Fetching the jobs of {plural(len(missing), 'run')}...", file=sys.stderr, flush=True)
    for run in missing:
        jobs[run.id], finished = run_jobs(api, repo, run)
        if cache and finished:
            try:
                cache.write(run, jobs[run.id])
            except OSError as exc:
                warn(f"not using the cache: {exc}")
                cache = None
    return jobs


def analyse(
    runs: list[Run], jobs: dict[int, list[dict]], weeks: list[str], args: argparse.Namespace
) -> list[Workflow]:
    workflows: dict[str, Workflow] = {}
    for run in runs:  # newest first
        week = week_of(run.started.astimezone(UTC).date())
        if week in weeks:
            workflow = workflows.setdefault(run.path, Workflow(run.workflow, run.path))
            workflow.add(week, jobs[run.id])
    for workflow in workflows.values():
        compared = weeks[: weeks.index(max(workflow.runs)) + 1]
        for step in workflow.steps.values():
            step.regression = compare(step, compared, args.min_percent, args.min_seconds)
    return sorted(workflows.values(), key=lambda workflow: (workflow.name, workflow.path))


def ordered(workflow: Workflow) -> list[Step]:
    return sorted(workflow.steps.values(), key=lambda step: (step.job, step.number, step.name))


def text(workflows: list[Workflow], weeks: list[str], args: argparse.Namespace) -> list[str]:
    lines = []
    for workflow in workflows:
        labels = [f"{step.job} / {step.name}" for step in ordered(workflow)]
        labels = [
            label if len(label) <= LABEL_WIDTH else label[: LABEL_WIDTH - 1] + "…"
            for label in labels
        ]
        width = max([len("job / step"), *map(len, labels)])
        lines += [
            "",
            f"{workflow.name} ({workflow.path})",
            f"  {'':<{width}}" + "".join(f"  {week:>13}" for week in weeks),
            f"  {'runs':<{width}}" + "".join(f"  {workflow.runs[week]:>13}" for week in weeks),
            f"  {'job / step':<{width}}" + f"  {'p50':>6} {'p95':>6}" * len(weeks),
        ]
        for step, label in zip(ordered(workflow), labels, strict=True):
            row = f"  {label:<{width}}"
            for week in weeks:
                values = step.durations.get(week)
                if values:
                    row += f"  {duration(percentile(values, 0.5)):>6}"
                    row += f" {duration(percentile(values, 0.95)):>6}"
                else:
                    row += f"  {'-':>6} {'-':>6}"
            if found := step.regression:
                percent = found["increase_percent"]
                row += f"  ! +{duration(found['increase_seconds'])}"
                row += "" if percent is None else f" (+{percent:.0f}%)"
            lines.append(row)
    slower = sum(1 for workflow in workflows for step in workflow.steps.values() if step.regression)
    rule = f"p50 at least {args.min_percent:g}% and {args.min_seconds:g}s above the weeks before"
    if slower:
        lines += ["", f"{plural(slower, 'step')} got slower in the latest week ({rule})."]
    else:
        lines += ["", f"No step got slower in the latest week ({rule})."]
    return lines


def as_json(
    workflows: list[Workflow], weeks: list[str], branch: str, args: argparse.Namespace
) -> dict:
    def stats(values: list[float] | None) -> dict:
        if not values:
            return {"samples": 0, "p50": None, "p95": None}
        p50, p95 = percentile(values, 0.5), percentile(values, 0.95)
        return {"samples": len(values), "p50": round(p50, 1), "p95": round(p95, 1)}

    return {
        "repository": args.repo,
        "workflow": args.workflow,
        "branch": branch,
        "weeks": weeks,
        "min_percent": args.min_percent,
        "min_seconds": args.min_seconds,
        "workflows": [
            {
                "name": workflow.name,
                "path": workflow.path,
                "runs": {week: workflow.runs[week] for week in weeks},
                "steps": [
                    {
                        "job": step.job,
                        "step": step.name,
                        "weeks": {week: stats(step.durations.get(week)) for week in weeks},
                        "regression": step.regression,
                    }
                    for step in ordered(workflow)
                ],
            }
            for workflow in workflows
        ],
    }


def report(args: argparse.Namespace, api: Api, today: date) -> int:
    branch = args.branch or default_branch(api, args.repo)
    since, weeks = window(today, args.weeks)
    runs, complete = list_runs(api, args.repo, args.workflow, branch, since)
    if not complete:
        warn(
            f"GitHub lists at most {MAX_PAGES * PER_PAGE} runs, so older ones are left out; "
            "use --workflow or fewer --weeks to see them all"
        )
    workflows = analyse(runs, load_jobs(api, args.repo, runs, not args.no_cache), weeks, args)
    if args.json:
        # ensure_ascii escapes every control character, so the JSON is safe on a terminal too.
        print(json.dumps(as_json(workflows, weeks, branch, args), indent=2), flush=True)
    else:
        scope = f"{args.workflow} on {branch}" if args.workflow else branch
        print(
            printable(f"{args.repo}, {scope}: {plural(len(runs), 'successful run')} since {since}"),
            flush=True,
        )
        if runs:
            print("\n".join(printable(line) for line in text(workflows, weeks, args)), flush=True)
    return 1 if any(step.regression for w in workflows for step in w.steps.values()) else 0


def main(argv: list[str] | None = None, api: Api = gh_api, today: date | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ci-drift",
        description="Show the p50 and p95 duration of every GitHub Actions step, week by week, "
        "and flag the steps that got slower. Reads successful runs with `gh api`.",
        epilog="Exit status: 0 when no step got slower, 1 when at least one did, 2 on errors.",
    )
    parser.add_argument("repo", metavar="OWNER/REPO", type=repository)
    parser.add_argument(
        "--workflow",
        type=workflow_file,
        metavar="FILE",
        help="only runs of this workflow file, such as ci.yml (default: every workflow)",
    )
    parser.add_argument(
        "--branch", metavar="NAME", help="runs on this branch (default: the default branch)"
    )
    parser.add_argument(
        "--weeks",
        type=week_count,
        default=4,
        metavar="N",
        help="how many weeks to show, this one included (default: 4)",
    )
    parser.add_argument(
        "--min-percent",
        type=threshold,
        default=20.0,
        metavar="PERCENT",
        help="flag a step when its p50 grew by at least this percentage (default: 20)",
    )
    parser.add_argument(
        "--min-seconds",
        type=threshold,
        default=30.0,
        metavar="SECONDS",
        help="and by at least this many seconds (default: 30)",
    )
    parser.add_argument(
        "--no-cache", action="store_true", help="do not read or write the cache of finished runs"
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--version", action="version", version=version("isumitjha-ci-drift"))
    args = parser.parse_args(argv)
    try:
        return report(args, api, today or datetime.now(UTC).date())
    except ApiError as exc:
        warn(str(exc))
        return 2
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # the reader went away, as with `| head`: stop quietly
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 2
    except Exception as exc:  # noqa: BLE001 - exit status 1 means "slower", so no crash may end with it
        warn(f"unexpected error: {exc!r}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
