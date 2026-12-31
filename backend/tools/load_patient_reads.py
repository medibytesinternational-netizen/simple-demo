"""Load test for patient reads and the read trail (Authorization Phase 6), against a running MediBytes server:

    python tools/load_patient_reads.py http://127.0.0.1:8000 --users 50 --duration 60 --scenario browse \
        --auth demo --accounts senior,junior,nurse --pg-dsn postgresql://...

Scenarios:
* browse: each virtual user opens a random patient record, waits 0.5-2 s, and repeats;
* ward-round: each virtual user opens every patient in turn with no pause (a burst).

Authentication:
* demo: the local demo sign-in (accounts are role keys: admin, senior, junior, nurse). It starts the ordinary signed
  session, so each request does the normal session lookup. Only a local development server with LOCAL_DEMO_LOGIN=1
  and a database on the same machine allows it;
* password: a real sign-in for each account (accounts are user names). The password is read from the LOAD_TEST_PASSWORD environment variable,
  never from the command line, and is never printed. Use dedicated test accounts without MFA on a staging host,
  never production.

Measured: throughput, latency p50/p95/p99, answers by status, and errors. With --pg-dsn (read-only queries):
* the peak number of database connections;
* the patient_reads rows added;
* reads the trail missed: a successful read with no row for the same person, patient, route and minute (plus or
  minus one minute, for clock edges);
* duplicate rows.

Give --pg-dsn without a password (for example postgresql://loadcheck@staging-db/medibytes) and supply it through
PGPASSWORD or a .pgpass file, so it does not appear in the process list. A read-only login is enough.

The output is one JSON document. Keep it as the evidence, and record the host, the commit and the settings with it.
A run on a developer laptop shows relative cost (with and without the read trail), not production capacity.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import ssl
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx

ROUTES = ("/api/patients/{patient_id}/timeline", "/api/patients/{patient_id}", "/api/patients/{patient_id}/state")
CSRF = {"X-Requested-With": "MediBytes"}
TLS = ssl.create_default_context()  # built once: certificate loading per client would dominate a laptop run


def client_for(base: str, account: str, auth: str) -> tuple[httpx.Client, str]:
    """A signed-in client and the staff id it acts as."""
    client = httpx.Client(base_url=base, timeout=60, verify=TLS)
    if auth == "demo":
        answer = client.post("/api/auth/demo", json={"role": account}, headers=CSRF)
    else:
        password = os.environ.get("LOAD_TEST_PASSWORD")
        if not password:
            sys.exit("Set LOAD_TEST_PASSWORD for --auth password")
        answer = client.post("/api/auth/login", json={"username": account, "password": password}, headers=CSRF)
    if answer.status_code != 200 or "user" not in answer.json():
        sys.exit(f"Sign-in failed for {account}: HTTP {answer.status_code} (MFA accounts cannot be used)")
    return client, answer.json()["user"]["id"]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))] * 1000, 1)


class Sampler(threading.Thread):
    """Peak database connections, sampled every 0.5 s (read-only)."""

    def __init__(self, dsn: str):
        super().__init__(daemon=True)
        import psycopg

        self.connection = psycopg.connect(dsn, autocommit=True)
        self.peak, self.stop = 0, threading.Event()

    def run(self):
        while not self.stop.is_set():
            count = self.connection.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
            ).fetchone()[0]
            self.peak = max(self.peak, count)
            self.stop.wait(0.5)


def run(args) -> dict:
    accounts = [a.strip() for a in args.accounts.split(",") if a.strip()]
    first, _ = client_for(args.base, accounts[0], args.auth)
    patients = [p["id"] for p in first.get("/api/patients").json()["patients"]][: args.max_patients]
    if not patients:
        sys.exit("No patients returned by /api/patients")
    with ThreadPoolExecutor(20) as pool:  # every virtual user signs in before the clock starts
        signed_in = list(pool.map(lambda n: client_for(args.base, accounts[n % len(accounts)], args.auth),
                                  range(args.users)))
    started_at = datetime.now(timezone.utc)
    latencies, statuses, reads, errors = [], {}, [], []
    lock, stop_at = threading.Lock(), time.monotonic() + args.duration

    def virtual_user(n: int):
        client, account = signed_in[n]
        rng, order = random.Random(n), list(patients)
        order = order[n % len(order):] + order[:n % len(order)]  # ward rounds start at different beds
        position = 0
        while time.monotonic() < stop_at:
            if args.scenario == "browse":
                patient = rng.choice(patients)
            else:
                patient, position = order[position % len(order)], position + 1
            route = rng.choice(ROUTES)
            begin = time.perf_counter()
            try:
                status = client.get(route.format(patient_id=patient)).status_code
            except httpx.HTTPError as exc:
                status = type(exc).__name__
            elapsed = time.perf_counter() - begin
            with lock:
                latencies.append(elapsed)
                statuses[str(status)] = statuses.get(str(status), 0) + 1
                if status == 200:
                    reads.append((account, patient, f"GET {route}", datetime.now(timezone.utc)))
                elif not isinstance(status, int):
                    errors.append(status)
            if args.scenario == "browse":
                time.sleep(rng.uniform(0.5, 2.0))
        client.close()

    sampler = Sampler(args.pg_dsn) if args.pg_dsn else None
    if sampler:
        sampler.start()
    threads = [threading.Thread(target=virtual_user, args=(n,)) for n in range(args.users)]
    wall = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    wall = time.perf_counter() - wall
    result = {
        "base": args.base, "scenario": args.scenario, "virtual_users": args.users, "duration_s": round(wall, 1),
        "accounts": len(accounts), "patients": len(patients), "requests": len(latencies),
        "throughput_rps": round(len(latencies) / wall, 1), "statuses": statuses,
        "latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
                       "p99": percentile(latencies, 99), "max": percentile(latencies, 100),
                       "mean": round(statistics.fmean(latencies) * 1000, 1) if latencies else None},
        "transport_errors": len(errors), "successful_reads": len(reads),
    }
    if sampler:
        sampler.stop.set()
        sampler.join()
        result["db_peak_connections"] = sampler.peak
        try:
            result.update(trail_check(sampler.connection, started_at, reads))
        except Exception as exc:  # e.g. the pre-read-trail baseline has no patient_reads table
            result["trail_check"] = f"not run: {type(exc).__name__}"
    return result


def trail_check(connection, started_at: datetime, reads: list) -> dict:
    """Compare the successful reads with the patient_reads rows written since the run began."""
    since = started_at.replace(second=0, microsecond=0) - timedelta(minutes=1)
    rows = connection.execute(
        "SELECT user_id, patient_id, route, read_at FROM patient_reads WHERE read_at >= %s", (since.replace(tzinfo=None),)
    ).fetchall()
    have = {(u, p, r, a.replace(tzinfo=None, second=0, microsecond=0)) for u, p, r, a in rows}
    missing = 0
    for account, patient, route, at in {(a, p, r, t.replace(second=0, microsecond=0, tzinfo=None)) for a, p, r, t in reads}:
        if not any((account, patient, route, at + timedelta(minutes=d)) in have for d in (-1, 0, 1)):
            missing += 1
    duplicates = connection.execute(
        "SELECT count(*) FROM (SELECT 1 FROM patient_reads WHERE read_at >= %s GROUP BY user_id, patient_id, route,"
        " read_at, break_glass_id HAVING count(*) > 1) d", (since.replace(tzinfo=None),)).fetchone()[0]
    return {"trail_rows_in_window": len(rows), "trail_reads_missing": missing, "trail_duplicate_rows": duplicates}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("--users", type=int, default=50)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--scenario", choices=("browse", "ward-round"), default="browse")
    parser.add_argument("--auth", choices=("demo", "password"), default="demo")
    parser.add_argument("--accounts", default="senior,junior,nurse")
    parser.add_argument("--max-patients", type=int, default=50)
    parser.add_argument("--pg-dsn", help="read-only PostgreSQL DSN (libpq form) for connection and trail checks")
    print(json.dumps(run(parser.parse_args()), indent=2))


if __name__ == "__main__":
    main()
