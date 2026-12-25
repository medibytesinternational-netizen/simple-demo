"""Measure whether failed sign-ins and reset attempts take the same time for a known and an unknown user name
(ASVS 6.3.8), against a running deployment:

    python tools/measure_auth_timing.py https://staging.example --known-user u_test --samples 200

Run it against a production-like host (same hardware class, database and settings), never the live one: it makes
hundreds of deliberately failed attempts. That host needs the sign-in throttle raised for the run
(LOGIN_MAX_FAILURES_PER_ACCOUNT and LOGIN_MAX_FAILURES_PER_DEVICE above the sample count), otherwise the answers
become 429 and the comparison is meaningless; the tool stops at the first 429. --known-user must be a dedicated test
account: it will get failed-attempt alerts (and notices, if USER_NOTICES=on). Only fixed wrong passwords and random
wrong codes are sent; nothing real is ever sent or printed. Cases are interleaved so drift affects all of them alike.
Keep the printed table as the evidence.
"""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable

WRONG_PASSWORD = "timing-check-wrong-password"  # never a real password
UNKNOWN_USER = "timing-check-no-such-user"


def cases(known_user: str) -> dict[str, tuple[str, dict]]:
    code = "-".join(base64.b32encode(secrets.token_bytes(32)).decode().rstrip("=")[i:i + 4] for i in range(0, 52, 4))
    return {
        "sign-in, known name": ("/api/auth/login", {"username": known_user, "password": WRONG_PASSWORD}),
        "sign-in, unknown name": ("/api/auth/login", {"username": UNKNOWN_USER, "password": WRONG_PASSWORD}),
        "reset, known name": ("/api/auth/reset", {"username": known_user, "code": code, "new_password": WRONG_PASSWORD}),
        "reset, unknown name": ("/api/auth/reset", {"username": UNKNOWN_USER, "code": code, "new_password": WRONG_PASSWORD}),
    }


def measure(send: Callable[[str, dict], int], plan: dict[str, tuple[str, dict]], samples: int,
            clock: Callable[[], float] = time.perf_counter) -> dict[str, list[float]]:
    """Milliseconds per case, interleaved. Raises on a 429 or on any answer other than the expected refusal."""
    times: dict[str, list[float]] = {name: [] for name in plan}
    for _ in range(samples):
        for name, (path, body) in plan.items():
            start = clock()
            status = send(path, body)
            elapsed = (clock() - start) * 1000
            if status == 429:
                raise RuntimeError("throttled (429): raise the sign-in limits on this host for the measurement")
            if status not in (400, 401):
                raise RuntimeError(f"{name}: unexpected status {status}")
            times[name].append(elapsed)
    return times


def summary(times: dict[str, list[float]]) -> list[str]:
    lines = []
    for name, values in times.items():
        ordered = sorted(values)
        n = len(ordered)
        lines.append(f"{name:24s} n={n:4d} median {statistics.median(ordered):8.2f} ms  "
                     f"p10 {ordered[n // 10]:8.2f}  p90 {ordered[n * 9 // 10]:8.2f}")
    return lines


def _sender(base: str) -> Callable[[str, dict], int]:
    def send(path: str, body: dict) -> int:  # a fresh request each time: no cookie, so an untrusted browser
        request = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json", "X-Requested-With": "MediBytes"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
    return send


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base_url")
    parser.add_argument("--known-user", required=True, help="a dedicated test account's user id")
    parser.add_argument("--samples", type=int, default=200)
    args = parser.parse_args(argv)
    send = _sender(args.base_url)
    plan = cases(args.known_user)
    measure(send, plan, 3)  # warm-up, not reported
    try:
        times = measure(send, plan, args.samples)
    except RuntimeError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    print("\n".join(summary(times)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
