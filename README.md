# ci-drift

[![CI](https://github.com/isumitjha/ci-drift/actions/workflows/ci.yml/badge.svg)](https://github.com/isumitjha/ci-drift/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

GitHub Actions shows how long each run took, one run at a time. When a test step creeps from three minutes to five over a few weeks, no single run looks wrong, and the slowdown goes unnoticed until the whole pipeline is slow. `ci-drift` reads the successful runs of the last few weeks and prints the median (p50) and p95 duration of every step, week by week. It flags the steps whose median went up, and exits 1 when there are any, so it can also run on a schedule and fail when CI gets slower.

## Install

Requires Python 3.13+ on macOS or Linux and the [GitHub CLI](https://cli.github.com), signed in with `gh auth login`.

```sh
uv tool install git+https://github.com/isumitjha/ci-drift
```

## Usage

```console
$ ci-drift owner/repo --weeks 3
Fetching the jobs of 6 runs...
owner/repo, main: 6 successful runs since 2026-11-16

CI (.github/workflows/ci.yml)
                                                       2026-W47       2026-W48       2026-W49
  runs                                                        2              2              2
  job / step                                         p50    p95     p50    p95     p50    p95
  lint / Set up job                                   2s     2s      2s     2s      2s     2s
  lint / Run actions/checkout@v6                      1s     1s      1s     1s      1s     1s
  lint / Run ruff                                    12s    12s     12s    12s     12s    12s
  lint / Complete job                                 0s     0s      0s     0s      0s     0s
  test (ubuntu-latest) / Set up job                   3s     3s      3s     3s      3s     3s
  test (ubuntu-latest) / Run actions/checkout@v6      2s     2s      2s     2s      2s     2s
  test (ubuntu-latest) / Run tests                 2m55s  3m00s   3m00s  3m05s   4m50s  4m59s  ! +1m53s (+63%)
  test (ubuntu-latest) / Upload coverage             20s    22s     21s    21s       -      -
  test (ubuntu-latest) / Check links                 10s    10s     10s    10s     11s    11s
  test (ubuntu-latest) / Smoke test                  31s    31s     30s    30s     30s    31s
  test (ubuntu-latest) / Complete job                 1s     1s      1s     1s      1s     1s

1 step got slower in the latest week (p50 at least 20% and 30s above the weeks before).
```

Each workflow gets a table. The columns are ISO weeks, Monday to Sunday in UTC, ending with the current one. `runs` counts the successful runs that started in each week, and each step shows the p50 and p95 of its duration in those runs; `-` means it did not run that week, for example because it was skipped.

The latest week with runs is compared with all the weeks before it. A step is flagged with `!` when its p50 in that week is at least 20% **and** at least 30 seconds above its p50 over the earlier weeks. Needing both keeps noise out: a 5-second step that doubles is not flagged, and neither is a 20-minute step that is 40 seconds slower. Change the thresholds with `--min-percent` and `--min-seconds`.

| Option | Default | |
| ------ | ------- | - |
| `--workflow FILE` | every workflow | Only runs of this workflow, by file name such as `ci.yml` (or `.github/workflows/ci.yml`) or by its numeric ID |
| `--branch NAME` | the repository's default branch | Only runs on this branch |
| `--job NAME` | every job | Only this job; repeat for more |
| `--queue` | | Also show how long each job waited for a runner |
| `--weeks N` | 4 | How many weeks to show, the current one included (2 to 52) |
| `--min-percent PERCENT` | 20 | How much a step's p50 must grow, in percent, to be flagged |
| `--min-seconds SECONDS` | 30 | How much it must grow in seconds |
| `--no-cache` | | Neither read nor write the cache |
| `--json` | | Print the report as JSON |
| `--markdown` | | Print the report as Markdown, for a job summary or an issue |

`--job` limits the report, and the exit status, to the jobs you name, which is useful when a workflow also has jobs whose speed you do not control, such as a deploy. A matrix job can be named with its values, `--job "test (ubuntu-latest)"`, or without them, `--job test`, which covers every combination. A name that matches no job in the runs is an error, so a typo cannot hide a slowdown.

`--queue` adds a `(queued)` row at the top of each job: the time from when the job was created to when a runner picked it up. It is flagged like a step, so a pool of self-hosted runners that can no longer keep up shows as a slowdown even when every step runs as fast as before. It is off by default because the wait for GitHub's hosted runners is outside your control.

`--json` has every week of every step, in seconds, with the number of samples, and a `regression` object for flagged steps:

```sh
ci-drift owner/repo --json | jq '.workflows[].steps[] | select(.regression) | {job, step, regression}'
```

```json
{
  "job": "test (ubuntu-latest)",
  "step": "Run tests",
  "regression": {
    "week": "2026-W49",
    "p50": 290.0,
    "baseline_p50": 177.5,
    "increase_seconds": 112.5,
    "increase_percent": 63.4
  }
}
```

`increase_percent` is `null` when the step used to take 0 seconds; such a step is flagged on `--min-seconds` alone. A `(queued)` row has `"step": null`.

`--markdown` prints the same report as Markdown tables, to add to a job summary or paste into an issue. Each cell is the p50 / p95 of that week:

```markdown
### Step durations: `owner/repo`, `main`

6 successful runs since 2026-11-16. Each cell is the p50 / p95 of a step's duration in that week (UTC).

#### `CI` (`.github/workflows/ci.yml`)

| Job / step | 2026-W47 | 2026-W48 | 2026-W49 | Change |
| :-- | --: | --: | --: | :-- |
| Runs | 2 | 2 | 2 |  |
| `lint / Run ruff` | 12s / 12s | 12s / 12s | 12s / 12s |  |
| `test (ubuntu-latest) / Run tests` | 2m55s / 3m00s | 3m00s / 3m05s | 4m50s / 4m59s | **+1m53s (+63%)** |
| `test (ubuntu-latest) / Upload coverage` | 20s / 22s | 21s / 21s | - / - |  |

1 step got slower in the latest week (p50 at least 20% and 30s above the weeks before).
```

Names are put in code spans, so a step name cannot add formatting, links or user mentions.

| Exit code | Meaning |
| --------- | ------- |
| 0 | No step got slower (also when there were no runs to compare) |
| 1 | At least one step got slower |
| 2 | Invalid options, gh missing or not signed in, an API error, or any other error |
| 130 | Interrupted with Ctrl-C |

### On a schedule

Because a slowdown makes the exit code 1, a weekly workflow can watch a repository, show the report in its job summary and fail when a step gets slower. gh is installed on GitHub's hosted runners and only needs a token:

```yaml
on:
  schedule:
    - cron: "0 6 * * 1"
permissions:
  actions: read
jobs:
  drift:
    runs-on: ubuntu-latest
    steps:
      - uses: astral-sh/setup-uv@1c37ad07a6a961277cf70c0d37d6f313000f5884 # v10.3.0
      - run: >-
          uvx --from git+https://github.com/isumitjha/ci-drift@v0.2.0 ci-drift "$GITHUB_REPOSITORY"
          --workflow ci.yml --markdown >> "$GITHUB_STEP_SUMMARY"
        env:
          GH_TOKEN: ${{ github.token }}
```

The cache starts empty on every run there, so each run makes one API call per workflow run in the window. The workflow token allows 1,000 requests an hour per repository; `--workflow` keeps the count down.

## How it works

1. Unless `--branch` is given, `gh api repos/OWNER/REPO` gives the default branch.
2. `gh api repos/OWNER/REPO/actions/runs` (or `actions/workflows/FILE/runs`) lists the successful runs on that branch created since the Monday the window starts on, 100 per page. GitHub also lists pull requests from forks whose branch has the same name, such as a fork's `main`; those are left out.
3. For each run, `gh api repos/OWNER/REPO/actions/runs/ID/jobs?filter=latest` gives the latest attempt of each job, so a job that was re-run counts once, with the attempt that passed.
4. Each run counts in the week its latest attempt started. A step's duration is from its start to its end; with `--queue`, a job's wait is from its creation to its start. Only successful jobs and successful steps count: skipped steps, cancelled ones and ones that failed in a job that went on (`continue-on-error`) are left out, so a step that hit its timeout does not skew the week.
5. Steps are grouped by workflow, job name and step name. Jobs are listed by name, and the steps of each job in the order they ran in the newest run. Each combination of a matrix job, such as `test (ubuntu-latest)`, is its own job; a renamed step starts a new row.

p50 and p95 interpolate linearly between the two nearest values, the same as numpy's default and `PERCENTILE.INC` in spreadsheets.

### Cache and rate limits

A finished run attempt never changes, so the jobs of each one are saved in `~/.cache/ci-drift/owner/repo/RUN-ATTEMPT.json`, with the owner and repository in lower case (`~/Library/Caches/ci-drift/` on macOS, or `$XDG_CACHE_HOME/ci-drift/` when that is set). A run that is re-run later gets a new attempt number and is fetched again, and runs whose jobs had not all finished are not saved. The first report for a repository makes one API call per run and can take a few minutes for a busy one; later reports list the runs and fetch only the new ones. gh's token allows 5,000 requests an hour.

GitHub lists at most 1,000 runs for a query like this. When the window has more, `ci-drift` says so and reports the newest 1,000; use `--workflow` or fewer `--weeks` to see them all.

The cache folder is created readable only by you. If other users can write to it, `ci-drift` warns and does not use it. A cache file that cannot be read is fetched again and replaced. Delete the folder at any time.

## Safety

- **Read-only.** It only sends GET requests, through `gh api --method GET`. Authentication is gh's job: `ci-drift` never reads or sees a token.
- **Fixed program, no shell.** gh is only run from absolute `PATH` entries, never from `.` or another relative entry, with an argument list instead of a shell, no stdin and a 60-second timeout per call.
- **Checked input.** `OWNER/REPO` and `--workflow` must be valid GitHub names before they become part of a URL, and every query value, such as the branch, is URL-encoded, so none of them can reach another API path, add parameters or use gh's `{owner}` placeholders. Run IDs and attempt numbers must be positive integers before they become a cache file name, so nothing is written outside the cache folder.
- **Clean output.** Control characters in anything from the API or gh, such as step names and error messages, are shown as `?`, so they cannot move the cursor, change the terminal title or hide text. `--json` escapes them, and `--markdown` puts names in code spans.

## Limits

- Only successful runs on one branch are measured, not pull requests from forks.
- A week with few runs gives a noisy p50; the `runs` row shows how many there were. The current week is usually partial.
- Steps with the same name in the same job are counted together.
- Weeks are in UTC.

## Development

```sh
uv sync
uv run ruff check . && uv run ruff format --check . && uv run ty check
uv run pytest
```

Tests answer API calls from responses in the shape GitHub returns (`tests/fixtures/`), either directly or through a stand-in for `gh` on a temporary `PATH`, so they need no network and no token. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
