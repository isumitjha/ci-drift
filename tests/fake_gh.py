"""Stands in for `gh` in the tests: records every call and answers `gh api` from a file of
API responses, without the network.

FAKE_GH_RESPONSES  JSON file mapping an endpoint (without its query) to the response
FAKE_GH_LOG        gets one JSON line per call, with the arguments and the environment
FAKE_GH_EXIT       exit with this status instead, after printing FAKE_GH_STDERR
FAKE_GH_STDOUT     print this instead of a response
FAKE_GH_SLEEP      seconds to wait before answering
"""

import json
import os
import sys
import time
from pathlib import Path

with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": sys.argv[1:], "env": dict(os.environ)}) + "\n")
time.sleep(float(os.environ.get("FAKE_GH_SLEEP", "0")))
if "FAKE_GH_EXIT" in os.environ:
    sys.stderr.write(os.environ.get("FAKE_GH_STDERR", ""))
    sys.exit(int(os.environ["FAKE_GH_EXIT"]))
if "FAKE_GH_STDOUT" in os.environ:
    sys.stdout.write(os.environ["FAKE_GH_STDOUT"])
    sys.exit(0)
responses = json.loads(Path(os.environ["FAKE_GH_RESPONSES"]).read_text(encoding="utf-8"))
endpoint = sys.argv[-1].partition("?")[0]
if endpoint not in responses:
    sys.exit("gh: Not Found (HTTP 404)")
print(json.dumps(responses[endpoint]))
