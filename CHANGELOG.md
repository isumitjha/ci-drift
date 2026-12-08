# Changelog

Notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0]

### Added

- `--queue` adds how long each job waited for a runner, from its creation to its start, as a `(queued)` row that is flagged like a step.
- `--job NAME` (repeatable) limits the report and the exit status to the named jobs. A matrix job's name without its values covers every combination; a name that matches no job is an error.
- `--markdown` prints the report as Markdown tables, for a job summary or an issue. Workflow, job and step names are put in code spans, so they cannot add formatting, links or mentions.

### Changed

- Cache files now also hold when each job was created and started. Files written by 0.1.0 are fetched again once.

## [0.1.0]

### Added

- `ci-drift OWNER/REPO` prints the p50 and p95 duration of every step of the successful runs on the default branch, for each ISO week of the last four, with one table per workflow. `--branch`, `--workflow` and `--weeks` change what is read.
- Steps whose p50 in the latest week is at least 20% and 30 seconds above their p50 in the weeks before are flagged, and make the exit status 1. `--min-percent` and `--min-seconds` change both thresholds.
- Skipped, cancelled and failed steps, jobs that did not succeed, and pull requests from forks with a branch of the same name are left out. A re-run job counts once, with its latest attempt.
- `--json` prints every week of every step, with the number of samples and the regression found.
- Runs and jobs are read with `gh api`, so gh does the authentication and `ci-drift` never sees a token. gh is only run from absolute `PATH` entries, without a shell and with a timeout.
- The jobs of each finished run attempt are cached in a private folder in the user's cache directory, so later reports stay well inside the API rate limit. `--no-cache` skips it.
- Control characters in names and messages from the API are replaced before they reach the terminal.
