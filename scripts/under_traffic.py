"""Asks questions non-stop while a command runs, and fails if a single one goes unanswered.

    python scripts/under_traffic.py -- kubectl -n rag delete pod rag-api-xyz

With --only-version v2, an answer from any other version also fails.
No retries: every question opens a new connection, so a gap of a few milliseconds shows up.
"""

import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter

QUESTION = {"question": "Quantos quilos posso levar na bagagem de mão?"}


def ask(url: str) -> dict:
    request = urllib.request.Request(
        f"{url}/ask", json.dumps(QUESTION).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.load(response)
    if not body["citations"]:
        raise ValueError(f"answer without a citation: {body['answer']}")
    return body


def run(url: str, command: list[str], workers: int = 4, margin_s: float = 3.0) -> dict:
    versions, pods, errors = Counter(), Counter(), Counter()
    slowest = 0.0
    lock, stop = threading.Lock(), threading.Event()

    def loop():
        nonlocal slowest
        while not stop.is_set():
            start = time.perf_counter()
            try:
                body = ask(url)
            except Exception as exc:
                with lock:
                    errors[f"{type(exc).__name__}: {exc}"] += 1
            else:
                with lock:
                    versions[body["version"]] += 1
                    pods[body["pod"]] += 1
                    slowest = max(slowest, time.perf_counter() - start)
            time.sleep(0.05)

    threads = [threading.Thread(target=loop) for _ in range(workers)]
    for t in threads:
        t.start()
    time.sleep(margin_s)
    exit_code = subprocess.run(command).returncode
    time.sleep(margin_s)
    stop.set()
    for t in threads:
        t.join()
    return {
        "answered": sum(versions.values()),
        "failed": sum(errors.values()),
        "errors": dict(errors),
        "by_version": dict(versions),
        "by_pod": dict(pods),
        "slowest_s": round(slowest, 2),
        "command_exit_code": exit_code,
    }


def passed(result: dict, only_version: str | None = None) -> bool:
    return (
        result["failed"] == 0
        and result["answered"] > 0
        and result["command_exit_code"] == 0
        and (only_version is None or set(result["by_version"]) == {only_version})
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--only-version")
    parser.add_argument("command", nargs="+")
    args = parser.parse_args()
    result = run(args.url, args.command)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(not passed(result, args.only_version))


if __name__ == "__main__":
    sys.exit(main())
