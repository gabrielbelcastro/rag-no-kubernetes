"""The traffic script is the judge of the cluster test, so it must notice a failure."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import util
from pathlib import Path

import pytest

spec = util.spec_from_file_location(
    "under_traffic", Path(__file__).resolve().parents[1] / "scripts" / "under_traffic.py"
)
under_traffic = util.module_from_spec(spec)
spec.loader.exec_module(under_traffic)

NOOP = [sys.executable, "-c", ""]


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        fail_on = None
        seen = 0

        def do_POST(self):
            Handler.seen += 1
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(503 if Handler.seen == Handler.fail_on else 200)
            self.end_headers()
            self.wfile.write(json.dumps({"citations": ["Art. 14"], "version": "v1", "pod": "p"}).encode())

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Handler, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def test_all_answered(server):
    result = under_traffic.run(server[1], NOOP, margin_s=0.3)
    assert result["failed"] == 0 and result["answered"] > 5
    assert result["by_version"] == {"v1": result["answered"]}


def test_one_failure_among_many_is_counted(server):
    server[0].fail_on = 3
    assert under_traffic.run(server[1], NOOP, margin_s=0.3)["failed"] == 1


def test_the_exit_code_of_the_command_is_reported(server):
    result = under_traffic.run(server[1], [sys.executable, "-c", "raise SystemExit(7)"], margin_s=0.1)
    assert result["command_exit_code"] == 7


@pytest.mark.parametrize(
    ("change", "only_version", "ok"),
    [
        ({}, None, True),
        ({}, "v2", True),
        ({"failed": 1}, None, False),
        ({"answered": 0}, None, False),
        ({"command_exit_code": 1}, None, False),
        ({"by_version": {"v2": 9, "v3-bad": 1}}, "v2", False),
        ({"by_version": {"v2": 9, "v3-bad": 1}}, None, True),
    ],
)
def test_verdict(change, only_version, ok):
    good = {"failed": 0, "answered": 10, "command_exit_code": 0, "by_version": {"v2": 10}}
    assert under_traffic.passed(good | change, only_version) is ok
