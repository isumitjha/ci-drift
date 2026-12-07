import copy
import json
import sys
from pathlib import Path
from urllib.parse import parse_qsl

import pytest

from ci_drift.github import ApiError

HERE = Path(__file__).parent
# API responses for octo-org/octo-repo: six successful runs of one workflow over three weeks.
RESPONSES = json.loads((HERE / "fixtures" / "octo-repo.json").read_text(encoding="utf-8"))


class FakeApi:
    """Answers like `gh api` from a dict of endpoint -> response, or -> function of the query
    parameters, and records every endpoint it was asked for."""

    def __init__(self, responses: dict) -> None:
        self.responses = copy.deepcopy(responses)
        self.calls: list[str] = []

    def __call__(self, endpoint: str):
        self.calls.append(endpoint)
        path, _, query = endpoint.partition("?")
        if path not in self.responses:
            raise ApiError(f"gh api {path} failed: gh: Not Found (HTTP 404)")
        response = self.responses[path]
        return response(dict(parse_qsl(query))) if callable(response) else copy.deepcopy(response)

    def paths(self) -> list[str]:
        return [call.partition("?")[0] for call in self.calls]


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    """The cache folder, inside the test's own folder instead of the user's."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "cache" / "ci-drift"


@pytest.fixture
def api():
    return FakeApi(RESPONSES)


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A stand-in for gh as the whole PATH. Returns a function that lists the calls it got."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "gh"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "fake_gh.py"}" "$@"\n')
    script.chmod(0o755)
    log = tmp_path / "gh-calls.jsonl"
    log.touch()
    responses = tmp_path / "gh-responses.json"
    responses.write_text(json.dumps(RESPONSES))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("FAKE_GH_LOG", str(log))
    monkeypatch.setenv("FAKE_GH_RESPONSES", str(responses))
    for name in ("FAKE_GH_EXIT", "FAKE_GH_STDERR", "FAKE_GH_STDOUT", "FAKE_GH_SLEEP"):
        monkeypatch.delenv(name, raising=False)

    def calls():
        return [json.loads(line) for line in log.read_text().splitlines()]

    return calls
